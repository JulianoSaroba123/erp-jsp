"""SF11-P04B: dados de apresentação do extrato, sem ORM ou gravação.

O resultado é uma projeção para o template compartilhado, nunca um título.
A aprovação continua sendo responsabilidade do fluxo bancário existente.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from app.financeiro.catalogo_financeiro_service import resolver_classificacao
from app.financeiro.lancamento_financeiro_service import resolver_composicao_lancamento
from app.financeiro.smart_finance_sugestoes_service import _texto


def _texto_exibicao(valor):
    return str(valor or '').replace('\x00', '').strip()


def _forma_pagamento(descricao):
    """Somente indicação explícita no histórico bancário, sem inferir por nome."""
    palavras = set(_texto(descricao).split())
    formas = set()
    if 'pix' in palavras:
        formas.add('pix')
    if 'boleto' in palavras:
        formas.add('boleto')
    if 'cheque' in palavras:
        formas.add('cheque')
    if 'cartao' in palavras and 'credito' in palavras:
        formas.add('cartao_credito')
    if 'cartao' in palavras and 'debito' in palavras:
        formas.add('cartao_debito')
    return next(iter(formas)) if len(formas) == 1 else None


def montar_dados_formulario_sf(extrato, sugestao, catalogo, *, descricao_padrao):
    """Projeção sem id persistido, sem alterar o extrato ou o catálogo.

    O chamador deve verificar previamente a conta, histórico de conciliação,
    candidatos e natureza especial. Campos sem evidência permanecem vazios.
    """
    if (not extrato.ativo or extrato.conciliado or extrato.lancamento_id is not None
            or extrato.tipo_movimento not in ('credito', 'debito')
            or type(extrato.data_movimento) is not date
            or type(extrato.id) is not int or extrato.id <= 0
            or type(extrato.conta_bancaria_id) is not int or extrato.conta_bancaria_id <= 0
            or not isinstance(extrato.valor, Decimal)):
        raise ValueError('Extrato inválido para apresentação.')
    valor = resolver_composicao_lancamento({'valor': extrato.valor})['valor']
    credito = extrato.tipo_movimento == 'credito'
    sugestao = sugestao or {}
    categoria = subcategoria = None
    descricao = _texto_exibicao(descricao_padrao)[:255]
    if sugestao.get('status') == 'sugerida':
        descricao = _texto_exibicao(sugestao.get('descricao'))[:255] or descricao
        try:
            categoria, subcategoria = resolver_classificacao(
                catalogo, sugestao.get('categoria'), sugestao.get('subcategoria'),
            )
        except ValueError:
            # Não sugerir um par histórico que já não é permitido.
            pass
    referencia = _texto_exibicao(extrato.documento)
    identificador = _texto_exibicao(extrato.identificador_externo)
    observacoes = [
        f'Referência bancária: extrato #{extrato.id}.',
        f'Descrição original: {_texto_exibicao(extrato.descricao)}',
    ]
    if referencia:
        observacoes.append(f'Documento/favorecido informado pelo banco: {referencia}')
    if identificador:
        observacoes.append(f'Identificador externo: {identificador}')
    moeda = f'{valor:,.2f}'.translate(str.maketrans({',': '.', '.': ','}))
    return SimpleNamespace(
        descricao=descricao or f'Movimentação bancária #{extrato.id}',
        valor_formatado=f'R$ {moeda}', valor_original=valor,
        juros=Decimal('0.00'), multa=Decimal('0.00'), desconto=Decimal('0.00'),
        tipo='conta_receber' if credito else 'conta_pagar',
        status='recebido' if credito else 'pago',
        data_lancamento=extrato.data_movimento,
        data_pagamento=extrato.data_movimento,
        data_vencimento=extrato.data_movimento,
        conta_bancaria_id=extrato.conta_bancaria_id,
        categoria=categoria, subcategoria=subcategoria,
        forma_pagamento=_forma_pagamento(extrato.descricao),
        numero_documento=identificador if 0 < len(identificador) <= 50 else None,
        cliente_id=None, fornecedor_id=None, centro_custo_id=None,
        recorrente=False, frequencia=None,
        observacoes='\n'.join(observacoes),
    )
