"""Smart Finance V1: importação confirmada e aprovação individual.

Usa o lote legado para conservar os bytes originais e o motor N:N para
conciliar. Não modifica o importador legado. Somente uma alocação integral
por aprovação; exceções permanecem na conciliação existente.
"""
import base64
import json
from datetime import datetime, timedelta
from hashlib import sha256
from decimal import Decimal

from sqlalchemy import func, or_
from app.extensoes import db
from app.financeiro.financeiro_model import (
    ContaBancaria as C, ExtratoBancario as E, LancamentoFinanceiro as L,
    ConciliacaoBancariaItem as I, ImportacaoLote, HistoricoFinanceiro,
)
from app.financeiro.smart_finance_previa_service import prever_importacao
from app.financeiro.extrato_importacao_service import ErroImportacaoExtrato
from app.financeiro.conciliacao_service import ConciliacaoInvalida, SolicitacaoAlocacao
from app.financeiro.conciliacao_adapter import executar_conciliacao_bancaria
from app.financeiro.bloqueios_os import bloquear_lancamentos_com_os
from app.financeiro.smart_finance_sugestoes_service import _texto
from app.financeiro.lancamento_financeiro_service import criar_lancamento_financeiro
from app.financeiro.catalogo_financeiro_service import consultar_catalogo
from app.financeiro.smart_finance_formulario_service import (
    normalizar_campos_formulario_sf, validar_cadastros_gravacao_sf, referencia_bancaria_sf,
)


def _hash(obj):
    return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def _limpo(valor, maximo, obrigatorio=False):
    if not isinstance(valor, str):
        raise ConciliacaoInvalida('Campo de texto inválido.')
    valor = valor.strip()
    if len(valor) > maximo or (obrigatorio and not valor) or '\x00' in valor:
        raise ConciliacaoInvalida('Campo obrigatório ou tamanho inválido.')
    return valor


def _id(v):
    if type(v) is not int or v <= 0:
        raise ConciliacaoInvalida('Identificador inválido.')
    return v


def resumo_previa(previa):
    """Prova da lista revisada, sem armazenar dados bancários no cookie."""
    return _hash([previa['arquivo_sha256'], previa['conta_id'], previa['formato'],
                  [[m['linha_origem'], m['fingerprint'], m['identificador_externo'], m['status_previa'], m['motivo'], m['extrato_existente_id'], m['candidatos_ids']] for m in previa['movimentos']], previa['erros']])


def importar_confirmado(conteudo, nome, conta_id, usuario, *, hash_arquivo, hash_previa):
    """Confirma somente candidatos novos; erros e ambiguidades não são gravados.

    Lote e extratos na mesma transação. O lock da conta serializa os uploads
    Smart Finance; os índices existentes protegem chaves exatas. Não concilia.
    O chamador deve fornecer hashes da prévia autenticada, não do formulário.
    """
    try:
        _id(conta_id)
        usuario = _limpo(usuario, 100, True)
        nome = _limpo(nome.replace('\\', '/').rsplit('/', 1)[-1], 255, True)
        if not isinstance(conteudo, bytes) or sha256(conteudo).hexdigest() != hash_arquivo:
            raise ErroImportacaoExtrato('Arquivo diferente da prévia. Analise novamente.')
        conta = C.query.filter_by(id=conta_id, ativo=True, ativa=True).populate_existing().with_for_update().one_or_none()
        if conta is None:
            raise ErroImportacaoExtrato('Conta inexistente ou inativa.')
        previa = prever_importacao(conteudo, nome, conta_id)
        novos = [m for m in previa['movimentos'] if m['status_previa'] == 'novo_candidato']
        revisoes = sum(m['status_previa'] == 'revisao' for m in previa['movimentos'])
        erros = len(previa['erros'])
        if resumo_previa(previa) != hash_previa:
            raise ErroImportacaoExtrato('A situação do extrato mudou. Analise novamente antes de importar.')
        if not novos:
            db.session.rollback()
            return dict(lote_id=None, importados=0, revisoes=revisoes, erros=erros)
        # Os bytes ficam no banco, não em arquivo temporário no disco do Render.
        # A configuração é exclusiva deste tipo de lote e não contém segredo.
        meta = dict(versao='JSP_SF_V1', conta_id=conta_id, sha256=hash_arquivo,
                    previa_sha256=hash_previa, arquivo_base64=base64.b64encode(conteudo).decode('ascii'),
                    revisoes=revisoes, erros=erros,
                    revisoes_detalhes=[dict(linha=m['linha_origem'], motivo=m['motivo'], candidatos=m['candidatos_ids'])
                                      for m in previa['movimentos'] if m['status_previa'] == 'revisao'])
        lote = ImportacaoLote(arquivo_nome=nome, tipo_arquivo=previa['formato'][:20],
            status='PARCIAL' if revisoes or erros else 'CONCLUIDA',
            total_linhas=previa['linhas_analisadas'], linhas_importadas=len(novos), linhas_erro=erros,
            erros_detalhes=json.dumps(previa['erros'], ensure_ascii=False),
            configuracao=json.dumps(meta, ensure_ascii=False, separators=(',', ':')),
            usuario=usuario, data_fim=datetime.utcnow(), ativo=True)
        db.session.add(lote)
        db.session.flush()
        for m in novos:
            db.session.add(E(conta_bancaria_id=conta_id, data_movimento=m['data_movimento'],
                descricao=(m['descricao'] or '')[:255], documento=(m['identificacao'] or m['documento'] or '')[:50],
                valor=m['valor'], tipo_movimento=m['tipo_movimento'], arquivo_origem=nome,
                identificador_externo=m['identificador_externo'], fingerprint_importacao=m['fingerprint'],
                conciliado=False, ativo=True,
                observacoes=f"Smart Finance V1 | lote #{lote.id} | SHA-256 {hash_arquivo} | linha/bloco {m['linha_origem']} | usuário {usuario}"))
        db.session.flush()
        resultado = dict(lote_id=lote.id, importados=len(novos), revisoes=revisoes, erros=erros)
        db.session.commit()
        return resultado
    except Exception:
        db.session.rollback()
        raise


def assinatura_extrato(e):
    return _hash([e.id, e.conta_bancaria_id, str(e.data_movimento), str(e.valor), e.tipo_movimento,
                  e.descricao, e.documento, e.fingerprint_importacao, e.identificador_externo])


def _tipos(e):
    if e.tipo_movimento == 'credito':
        return ('receita', 'conta_receber'), 'recebido'
    if e.tipo_movimento == 'debito':
        return ('despesa', 'conta_pagar'), 'pago'
    raise ConciliacaoInvalida('Natureza bancária inválida.')


def _especial(*campos):
    return any(any(p in _texto(c) for p in ('transfer', 'estorno', 'reembolso', 'devolucao')) for c in campos)


def candidatos_exatos(e):
    """Títulos plausíveis de valor integral; não é prova de inexistência.

    Inclui contas não definidas. Histórico de alocação exige fluxo legado.
    Títulos pagos antigos só aparecem em janela de 10 dias; pendentes sem limite.
    """
    tipos, quitado = _tipos(e)
    return (L.query.filter(L.ativo.is_(True), func.lower(func.trim(L.tipo)).in_(tipos), L.valor == e.valor,
        or_(L.conta_bancaria_id == e.conta_bancaria_id, L.conta_bancaria_id.is_(None)),
        or_(func.lower(func.trim(L.status)).in_(('pendente', 'vencido')), (func.lower(func.trim(L.status)) == quitado) &
            L.data_pagamento.between(e.data_movimento - timedelta(days=10), e.data_movimento + timedelta(days=10))),
        ~db.session.query(I.id).filter(I.lancamento_id == L.id, I.ativo.is_(True)).exists(),
        ~db.session.query(E.id).filter(E.lancamento_id == L.id, E.ativo.is_(True), E.conciliado.is_(True)).exists())
        .order_by(L.data_vencimento.desc(), L.id.desc()))


def categorias_aprovacao(e):
    """Catálogo comum, com exclusões próprias da aprovação bancária."""
    tipos, _ = _tipos(e)
    return {
        cat: [sub for sub in subs if not _especial(sub)]
        for cat, subs in consultar_catalogo(tipos[1]).items()
        if not _especial(cat)
    }


def descricao_bancaria(e):
    desc = str(e.descricao or '').strip()
    doc = str(e.documento or '').strip()
    if doc and _texto(doc) not in _texto(desc):
        desc = f'{desc} - {doc}'
    return desc[:255]


def aprovar_movimento(extrato_id, usuario, *, assinatura, acao, lancamento_id=None,
                      descricao='', categoria='', subcategoria='', conferido=False,
                      campos_formulario=None):
    """Conciliação integral de um extrato, com commit único e repetição segura."""
    try:
        _id(extrato_id)
        usuario = _limpo(usuario, 100, True)
        if conferido is not True or acao not in ('vincular', 'criar'):
            raise ConciliacaoInvalida('Confirme a revisão e selecione uma ação.')
        campos_v11 = None
        if campos_formulario is not None:
            if acao != 'criar':
                raise ConciliacaoInvalida('Campos do formulário não se aplicam a título existente.')
            try:
                campos_v11 = normalizar_campos_formulario_sf(campos_formulario)
            except ValueError as exc:
                raise ConciliacaoInvalida(str(exc)) from exc
        if acao == 'vincular':
            _id(lancamento_id)
            descricao = categoria = subcategoria = ''
        else:
            if lancamento_id is not None:
                raise ConciliacaoInvalida('Escolha apenas uma ação.')
            descricao = _limpo(descricao, 255, True)
            categoria = _limpo(categoria, 100, True)
            subcategoria = _limpo(subcategoria, 100)
            if _especial(categoria, subcategoria):
                raise ConciliacaoInvalida('Transferências, estornos e reembolsos exigem o fluxo específico.')
        prova = [extrato_id, assinatura, usuario, acao, lancamento_id, descricao, categoria, subcategoria]
        if campos_v11 is not None:
            prova.extend(['V1.1', campos_v11])
        chave = _hash(prova)
        versao = 'V1.1' if campos_v11 is not None else 'V1'
        nota = f'Smart Finance {versao} | aprovação {chave}'
        e = E.query.filter_by(id=extrato_id, ativo=True).populate_existing().with_for_update().one_or_none()
        if e is None or assinatura_extrato(e) != assinatura:
            raise ConciliacaoInvalida('Movimento inexistente ou alterado. Atualize a revisão.')
        itens = I.query.filter_by(extrato_id=e.id).populate_existing().all()
        if e.conciliado:
            ativos = [i for i in itens if i.ativo]
            if len(ativos) == 1 and ativos[0].valor_conciliado == e.valor and nota == ativos[0].observacoes:
                resultado = dict(extrato_id=e.id, lancamento_id=ativos[0].lancamento_id, ja_aprovado=True)
                db.session.rollback()
                return resultado
            raise ConciliacaoInvalida('Extrato já conciliado; não será alterado.')
        if itens or e.lancamento_id is not None:
            raise ConciliacaoInvalida('Extrato parcial ou com histórico. Utilize a conciliação existente.')
        if C.query.filter_by(id=e.conta_bancaria_id, ativo=True, ativa=True).one_or_none() is None:
            raise ConciliacaoInvalida('Conta inativa.')
        if not isinstance(e.valor, Decimal) or not e.valor.is_finite() or e.valor <= 0:
            raise ConciliacaoInvalida('Valor do extrato inválido.')
        tipos, quitado = _tipos(e)
        # A mesma proteção vale para criar e vincular. O documento pode
        # carregar a natureza especial que não aparece na descrição.
        if _especial(e.descricao, e.documento):
            raise ConciliacaoInvalida('Movimento especial: utilize o fluxo existente.')
        if acao == 'criar':
            if _especial(descricao):
                raise ConciliacaoInvalida('Movimento especial: utilize o fluxo existente.')
            if candidatos_exatos(e).first() is not None:
                raise ConciliacaoInvalida('Existe título de valor compatível. Confira antes de criar.')
            opcoes = categorias_aprovacao(e)
            try:
                dados = dict(descricao=descricao, categoria=categoria, subcategoria=subcategoria)
                if campos_v11 is not None:
                    validar_cadastros_gravacao_sf(db.session, campos_v11)
                    dados.update(campos_v11)
                    referencia = referencia_bancaria_sf(e)
                    observacao = dados.pop('observacoes')
                    # A referência real permanece mesmo que o usuário apague ou altere a sugestão.
                    dados['observacoes'] = observacao if (observacao == referencia or observacao.startswith(referencia + '\n')) else '\n'.join(x for x in (observacao, referencia) if x)
                l = criar_lancamento_financeiro(
                    db.session,
                    dados,
                    extrato=e, usuario=usuario, catalogo=opcoes,
                    observacao_auditoria=nota,
                )
            except ValueError as exc:
                raise ConciliacaoInvalida(
                    f'Dados financeiros inválidos: {exc}' if campos_v11 is not None
                    else f'Selecione categoria e subcategoria válidas para este movimento. {exc}'
                ) from exc
            anterior = None
            comercial = False
        else:
            titulos = bloquear_lancamentos_com_os(db.session, [lancamento_id])
            if len(titulos) != 1:
                raise ConciliacaoInvalida('Título inexistente.')
            l = titulos[0]
            if (not l.ativo or l.tipo not in tipos or l.valor != e.valor or
                    l.conta_bancaria_id not in (None, e.conta_bancaria_id) or
                    l.status not in ('pendente', 'vencido', quitado) or
                    _especial(l.origem, l.categoria, l.subcategoria, l.descricao) or l.pedido_id is not None):
                raise ConciliacaoInvalida('Título incompatível. Utilize a conciliação existente.')
            if I.query.filter_by(lancamento_id=l.id).first() or E.query.filter_by(lancamento_id=l.id, ativo=True).first():
                raise ConciliacaoInvalida('Título já vinculado ou com histórico; utilize a conciliação existente.')
            anterior = l.status
            if anterior == quitado:
                if l.data_pagamento != e.data_movimento or l.conta_bancaria_id != e.conta_bancaria_id:
                    raise ConciliacaoInvalida('Título quitado com data/conta divergente; revise no fluxo existente.')
            elif l.data_pagamento is not None:
                raise ConciliacaoInvalida('Título pendente com data de pagamento; revisão necessária.')
            comercial = bool(l.ordem_servico_id or l.ordem_servico_parcela_id or l.proposta_id or l.proposta_parcela_id)
            if not comercial and str(l.origem or '').strip().upper() in ('ORDEM_SERVICO', 'PROPOSTA', 'PEDIDO'):
                raise ConciliacaoInvalida('Título de origem comercial sem vínculo; revisão necessária.')
            if comercial:
                if e.tipo_movimento != 'credito' or l.tipo != 'conta_receber' or anterior == 'vencido':
                    raise ConciliacaoInvalida('Vínculo comercial exige o fluxo existente.')
                if l.ordem_servico_id:
                    if (l.origem != 'ORDEM_SERVICO' or l.proposta_id or l.proposta_parcela_id or
                        not l.ordem_servico.ativo or l.ordem_servico.tipo_os != 'comercial' or str(l.ordem_servico.status or '').strip().lower().startswith('cancel')):
                        raise ConciliacaoInvalida('OS incompatível; revisão necessária.')
                elif (l.origem != 'PROPOSTA' or not l.proposta_id or not l.proposta_parcela_id or
                      not l.proposta.ativo or str(l.proposta.status).lower().startswith('cancel')):
                    raise ConciliacaoInvalida('Proposta incompatível; revisão necessária.')
            if anterior != quitado:
                # Antes de executar o finalizador comercial, persistir a proteção
                # contra delta bancário; o adapter recarrega o título com locks.
                l.sem_movimentacao_bancaria = True
                l.conta_bancaria_id = e.conta_bancaria_id
                db.session.flush()
        tid = l.id
        executar_conciliacao_bancaria(e.id, [SolicitacaoAlocacao(lancamento_id=tid, valor=e.valor)],
                                     usuario=usuario, observacoes=nota, commit_proprio=False)
        if acao == 'vincular' and anterior != quitado and not comercial:
            l.status = quitado
            l.data_pagamento = e.data_movimento
            l.usuario_editor = usuario
        if l.status != quitado or l.data_pagamento != e.data_movimento or not e.conciliado:
            raise ConciliacaoInvalida('Baixa integral não confirmada; nenhuma alteração será mantida.')
        db.session.add(HistoricoFinanceiro(lancamento_id=tid, campo_alterado='status',
            valor_anterior=anterior, valor_novo=quitado, usuario=usuario,
            acao='criacao' if acao == 'criar' else ('edicao' if anterior == quitado else 'pagamento'), motivo=nota))
        db.session.flush()
        resultado = dict(extrato_id=e.id, lancamento_id=tid, ja_aprovado=False)
        db.session.commit()
        return resultado
    except Exception:
        db.session.rollback()
        raise
