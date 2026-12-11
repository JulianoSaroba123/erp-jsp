"""SF11-P03: criação financeira comum, sem controle de transação.

O chamador confirma ou desfaz a transação. Extratos devem chegar bloqueados
e validados pelo Smart Finance; este serviço não substitui a conciliação N:N.
"""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.financeiro.financeiro_compat import status_eh_pago
from app.financeiro.catalogo_financeiro_service import resolver_classificacao

CENTAVO = Decimal('0.01')
LIMITE = Decimal('9999999999.99')
TIPOS = ('receita', 'despesa', 'conta_receber', 'conta_pagar')
STATUS = ('pendente', 'pago', 'recebido', 'cancelado', 'vencido')
BRL = re.compile(r'-?(?:[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+)(?:,[0-9]{1,2})?')


def _moeda(valor, campo, *, opcional=False):
    if valor is None or valor == '':
        if opcional:
            return Decimal('0.00')
        raise ValueError(f'{campo} é obrigatório.')
    if isinstance(valor, Decimal):
        numero = valor
    elif isinstance(valor, str):
        texto = valor.strip()
        if texto.startswith('R$'):
            texto = texto[2:].strip()
        if not BRL.fullmatch(texto):
            raise ValueError(f'{campo} inválido. Utilize o formato monetário brasileiro.')
        try:
            numero = Decimal(texto.replace('.', '').replace(',', '.'))
        except InvalidOperation as exc:
            raise ValueError(f'{campo} inválido.') from exc
    else:
        raise ValueError(f'{campo} inválido.')
    if not numero.is_finite() or numero < 0 or numero > LIMITE:
        raise ValueError(f'{campo} fora dos limites permitidos.')
    if numero != numero.quantize(CENTAVO):
        raise ValueError(f'{campo} deve ter no máximo duas casas decimais.')
    return numero.quantize(CENTAVO)


def resolver_composicao_lancamento(form):
    original = form.get('valor_original')
    if original is None or original == '':
        original = form.get('valor')
    original = _moeda(original, 'Valor original')
    juros = _moeda(form.get('juros'), 'Juros', opcional=True)
    multa = _moeda(form.get('multa'), 'Multa', opcional=True)
    desconto = _moeda(form.get('desconto'), 'Desconto', opcional=True)
    valor = original + juros + multa - desconto
    if original <= 0:
        raise ValueError('Valor original deve ser maior que zero.')
    if not 0 < valor <= LIMITE:
        raise ValueError('Valor final deve ser positivo e caber no campo monetário.')
    return dict(valor=valor, valor_original=original, juros=juros,
                multa=multa, desconto=desconto)


def _data(valor):
    if type(valor) is date:
        return valor
    if isinstance(valor, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', valor):
        return datetime.strptime(valor, '%Y-%m-%d').date()
    raise ValueError('Data inválida. Utilize AAAA-MM-DD.')


def resolver_data_pagamento(status, data_pagamento_str, data_lancamento, data_existente=None):
    """Mantém a semântica do financeiro tradicional, inclusive na edição."""
    if not status_eh_pago(status):
        return data_existente
    if data_pagamento_str:
        return _data(data_pagamento_str)
    return data_existente or data_lancamento


def _id(valor, campo):
    if valor is None or valor == '':
        return None
    if type(valor) is int:
        resultado = valor
    elif isinstance(valor, str) and re.fullmatch(r'[0-9]+', valor):
        resultado = int(valor)
    else:
        raise ValueError(f'{campo} inválido.')
    if not 0 < resultado <= 2147483647:
        raise ValueError(f'{campo} inválido.')
    return resultado


def _texto(valor, campo, limite=None, *, obrigatorio=False):
    if valor is not None and (not isinstance(valor, str) or '\x00' in valor):
        raise ValueError(f'{campo} inválido.')
    if obrigatorio and not (valor or '').strip():
        raise ValueError(f'{campo} é obrigatória.')
    if limite is not None and len(valor or '') > limite:
        raise ValueError(f'{campo} excede {limite} caracteres.')
    return valor


def preparar_lancamento(form, *, extrato=None, usuario=None, catalogo=None,
                        observacao_auditoria=None):
    """Valida e devolve somente atributos autorizados para o novo título.

    Campos bancários são derivados do extrato, nunca de valores ocultos do
    formulário. Vínculos comerciais são exclusivos dos fluxos existentes.
    O formulário manual mantém os quatro tipos e as categorias livres até P04.
    """
    dados = dict(form)
    bancario = extrato is not None
    if any(dados.get(k) for k in ('ordem_servico_id', 'ordem_servico_parcela_id',
                                  'proposta_id', 'proposta_parcela_id', 'pedido_id',
                                  'custo_fixo_id')):
        raise ValueError('Vínculo comercial ou recorrência especial exige o fluxo específico.')
    if bancario:
        if (not extrato.ativo or extrato.conciliado or extrato.lancamento_id is not None
                or extrato.tipo_movimento not in ('credito', 'debito')):
            raise ValueError('Extrato inválido para criação de título.')
        credito = extrato.tipo_movimento == 'credito'
        if catalogo is None:
            raise ValueError('Catálogo obrigatório para lançamento bancário.')
        dados.update(tipo='conta_receber' if credito else 'conta_pagar',
                     status='recebido' if credito else 'pago',
                     data_lancamento=extrato.data_movimento,
                     data_pagamento=extrato.data_movimento,
                     conta_bancaria_id=extrato.conta_bancaria_id,
                     valor=extrato.valor, recorrente=False)
    if dados.get('valor') is None or dados.get('valor') == '':
        raise ValueError('Valor é obrigatório.')
    composicao = resolver_composicao_lancamento(dados)
    if bancario and composicao['valor'] != _moeda(extrato.valor, 'Valor do extrato'):
        raise ValueError('Valor final deve coincidir com o extrato.')
    tipo = dados.get('tipo')
    status = dados.get('status', 'pendente')
    if tipo not in TIPOS:
        raise ValueError('Tipo financeiro inválido.')
    if status not in STATUS:
        raise ValueError('Status financeiro inválido.')
    if (status == 'pago' and tipo in ('receita', 'conta_receber')
            or status == 'recebido' and tipo in ('despesa', 'conta_pagar')):
        raise ValueError('Status incompatível com o tipo financeiro.')

    descricao = _texto(dados.get('descricao'), 'Descrição', 255, obrigatorio=True)
    categoria = _texto(dados.get('categoria'), 'Categoria', 100)
    subcategoria = _texto(dados.get('subcategoria'), 'Subcategoria', 100)
    if catalogo is not None:
        categoria, subcategoria = resolver_classificacao(catalogo, categoria, subcategoria)
    data_lancamento = _data(dados['data_lancamento']) if dados.get('data_lancamento') else date.today()
    vencimento = dados.get('data_vencimento')
    if bancario and not vencimento:
        vencimento = extrato.data_movimento
    recorrente = bool(dados.get('recorrente'))
    frequencia = dados.get('frequencia') if recorrente else None
    if frequencia not in (None, '', 'mensal', 'anual', 'semanal'):
        raise ValueError('Frequência inválida.')

    observacoes = _texto(dados.get('observacoes'), 'Observações')
    resultado = dict(composicao, descricao=descricao, tipo=tipo, status=status,
                     categoria=categoria, subcategoria=subcategoria,
                     data_lancamento=data_lancamento,
                     data_vencimento=_data(vencimento) if vencimento else None,
                     data_pagamento=resolver_data_pagamento(status, dados.get('data_pagamento'), data_lancamento),
                     observacoes=observacoes,
                     numero_documento=_texto(dados.get('numero_documento'), 'Documento', 50),
                     forma_pagamento=_texto(dados.get('forma_pagamento'), 'Forma de pagamento', 50),
                     cliente_id=_id(dados.get('cliente_id'), 'Cliente'),
                     fornecedor_id=_id(dados.get('fornecedor_id'), 'Fornecedor'),
                     conta_bancaria_id=_id(dados.get('conta_bancaria_id'), 'Conta bancária'),
                     centro_custo_id=_id(dados.get('centro_custo_id'), 'Centro de custo'),
                     recorrente=recorrente, frequencia=frequencia or None)
    if bancario:
        usuario = _texto(usuario, 'Identificação do usuário', 100, obrigatorio=True)
        nota = _texto(observacao_auditoria, 'Nota de auditoria', obrigatorio=True)
        resultado.update(origem='IMPORTACAO', sem_movimentacao_bancaria=True,
                         ativo=True, usuario_criador=usuario, usuario_editor=usuario,
                         observacoes='\n'.join(x for x in (observacoes, nota) if x))
    return resultado


def _validar_relacionamentos(session, atributos):
    """Valida referências opcionais antes de inserir; não cria cadastros."""
    from app.cliente.cliente_model import Cliente
    from app.fornecedor.fornecedor_model import Fornecedor
    from app.financeiro.financeiro_model import ContaBancaria, CentroCusto

    referencias = (
        ('cliente_id', Cliente, 'Cliente', {}),
        ('fornecedor_id', Fornecedor, 'Fornecedor', {}),
        ('conta_bancaria_id', ContaBancaria, 'Conta bancária', {'ativa': True}),
        ('centro_custo_id', CentroCusto, 'Centro de custo', {}),
    )
    with session.no_autoflush:
        for campo, modelo, nome, filtros in referencias:
            identificador = atributos[campo]
            if identificador is None:
                continue
            if session.query(modelo).filter_by(
                id=identificador, ativo=True, **filtros
            ).one_or_none() is None:
                raise ValueError(f'{nome} inexistente ou inativo.')


def criar_lancamento_financeiro(session, form, **contexto):
    """Adiciona e executa flush, sem commit nem rollback próprios."""
    from app.financeiro.financeiro_model import LancamentoFinanceiro

    atributos = preparar_lancamento(form, **contexto)
    _validar_relacionamentos(session, atributos)
    lancamento = LancamentoFinanceiro(**atributos)
    session.add(lancamento)
    session.flush()
    return lancamento
