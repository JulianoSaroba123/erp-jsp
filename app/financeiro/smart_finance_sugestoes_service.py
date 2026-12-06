"""Smart Finance V1: sugestões consultivas por histórico conciliado.

Não cria títulos, não altera saldo e não substitui o ranking de títulos
existentes de conciliacao_match.js. Nunca replica vínculos de OS/parcela.
"""
from collections import defaultdict
import re
import unicodedata

_GENERICOS = set('pix enviado recebido envio recebimento pagamento compra debito credito transferencia transf bancaria bancario banco boleto cartao conta dinheiro saque deposito ajuste tarifa transacao documento via para por ltda me eireli epp comercio comercial empresa servico servicos industrial'.split())


def _texto(valor):
    s = unicodedata.normalize('NFKD', str(valor or '').casefold())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z0-9]+', s))


def _chave(tipo, descricao, documento):
    d, doc = _texto(descricao), _texto(documento)
    palavras = (d + ' ' + doc).split()
    digitos = re.sub(r'\D', '', str(documento or ''))
    doc_fiscal = len(digitos) in (11, 14) and not re.search(r'[a-z]', doc)
    if tipo not in ('credito', 'debito') or not d:
        return None
    if not doc_fiscal and not any(len(p) >= 4 and p.isalpha() and p not in _GENERICOS for p in palavras):
        return None
    # Não confundir dois favorecidos diferentes com base no valor/data.
    return tipo, d, doc


def _sugerir(m, historico):
    base = dict(status='sem_historico', motivo='sem_correspondencia', categoria=None,
                subcategoria=None, descricao=None, evidencias_ids=[], ocorrencias=0)
    if m.get('status_previa') not in ('novo_candidato', 'ja_importado'):
        return dict(base, status='nao_aplicavel', motivo='movimento_em_revisao_ou_conciliado')
    chave = _chave(m['tipo_movimento'], m['descricao'], m.get('identificacao') or m.get('documento'))
    if chave is None:
        return dict(base, motivo='identidade_insuficiente')
    candidatos = [h for h in historico.get(chave, ()) if h.data_movimento <= m['data_movimento']
                  and h.extrato_id != m.get('extrato_existente_id')]
    if not candidatos:
        return base
    base.update(evidencias_ids=[h.extrato_id for h in candidatos[:5]], ocorrencias=len(candidatos))
    classificacoes = {(str(h.categoria or '').strip(), str(h.subcategoria or '').strip()) for h in candidatos}
    # Uma classificação vazia ou conflitante não é escolhida por maioria.
    if len(classificacoes) != 1 or not next(iter(classificacoes))[0]:
        return dict(base, status='revisao', motivo='historico_divergente_ou_incompleto')
    categoria, subcategoria = next(iter(classificacoes))
    if any('transfer' in _texto(x) or 'estorno' in _texto(x) or 'reembolso' in _texto(x) for x in (categoria, subcategoria)):
        return dict(base, status='revisao', motivo='natureza_especial')
    # Descrição bancária original, sem copiar número de OS ou detalhes antigos.
    descricao = str(m['descricao']).strip()
    doc = str(m.get('identificacao') or m.get('documento') or '').strip()
    if doc and _texto(doc) not in _texto(descricao):
        descricao = f'{descricao} - {doc}'
    return dict(base, status='sugerida', motivo='historico_concordante', categoria=categoria,
                subcategoria=subcategoria or None, descricao=descricao[:255])


def sugerir_classificacoes(conta_id, movimentos, *, session=None):
    """Uma sugestão por movimento, na mesma ordem. Entrada = prévia do importador.

    Histórico somente da conta, conciliação N:N integral de 1 extrato/1 título,
    título ativo liquidado, sem transferências. Sem autoflush/commit/rollback.
    A classificação não demonstra inexistência de título nem autoriza criá-lo.
    """
    from sqlalchemy import func, or_
    from app.extensoes import db
    from app.financeiro.financeiro_model import ContaBancaria, ExtratoBancario as E, LancamentoFinanceiro as L, ConciliacaoBancariaItem as I
    from app.financeiro.extrato_importacao_service import ErroImportacaoExtrato
    if type(conta_id) is not int or conta_id <= 0:
        raise ErroImportacaoExtrato('Conta bancária inválida.')
    if session is None:
        session = db.session
    movimentos = list(movimentos)
    if len(movimentos) > 5000:
        raise ErroImportacaoExtrato('Limite de 5000 movimentos.')
    chaves = {_chave(m['tipo_movimento'], m['descricao'], m.get('identificacao') or m.get('documento'))
              for m in movimentos if m.get('status_previa') in ('novo_candidato', 'ja_importado')}
    chaves.discard(None)
    historico = defaultdict(list)
    with session.no_autoflush:
        if session.query(ContaBancaria.id).filter_by(id=conta_id, ativo=True, ativa=True).one_or_none() is None:
            raise ErroImportacaoExtrato('Conta inexistente ou inativa.')
        if chaves:
            por_extrato = session.query(I.extrato_id.label('id')).filter(I.ativo.is_(True)).group_by(I.extrato_id).having(func.count(I.id) == 1).subquery()
            por_titulo = session.query(I.lancamento_id.label('id')).filter(I.ativo.is_(True)).group_by(I.lancamento_id).having(func.count(I.id) == 1).subquery()
            tipo = func.lower(func.trim(L.tipo))
            status = func.lower(func.trim(L.status))
            registros = (session.query(E.id.label('extrato_id'), E.data_movimento, E.descricao, E.documento,
                         E.tipo_movimento, L.categoria, L.subcategoria)
                .select_from(E).join(I, I.extrato_id == E.id).join(L, L.id == I.lancamento_id)
                .join(por_extrato, por_extrato.c.id == E.id).join(por_titulo, por_titulo.c.id == L.id)
                .filter(E.conta_bancaria_id == conta_id, E.ativo.is_(True), E.conciliado.is_(True),
                        I.ativo.is_(True), L.ativo.is_(True), E.data_movimento <= max(m['data_movimento'] for m in movimentos),
                        I.valor_conciliado == func.abs(E.valor), I.valor_conciliado == func.abs(L.valor),
                        or_(L.conta_bancaria_id == conta_id, L.conta_bancaria_id.is_(None)),
                        or_(L.origem.is_(None), ~func.lower(func.trim(L.origem)).like('%transfer%')),
                        or_((E.tipo_movimento == 'credito') & tipo.in_(('receita','conta_receber')) & (status == 'recebido'),
                            (E.tipo_movimento == 'debito') & tipo.in_(('despesa','conta_pagar')) & (status == 'pago')))
                .order_by(E.data_movimento.desc(), E.id.desc()).all())
            for h in registros:
                chave = _chave(h.tipo_movimento, h.descricao, h.documento)
                if chave in chaves:
                    historico[chave].append(h)
    return [_sugerir(m, historico) for m in movimentos]
