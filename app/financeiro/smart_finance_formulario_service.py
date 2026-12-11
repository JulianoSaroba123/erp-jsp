"""SF11-P04B: dados de apresentação do extrato, sem ORM ou gravação.

O resultado é uma projeção para o template compartilhado, nunca um título.
A aprovação continua sendo responsabilidade do fluxo bancário existente.
"""
import re
import unicodedata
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
    identificador = _texto_exibicao(extrato.identificador_externo)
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
        observacoes=referencia_bancaria_sf(extrato),
    )

def _nome_chave(valor):
    # Preserva acentos e pontuação; não usa aproximação nem substring.
    return ' '.join(unicodedata.normalize('NFC', str(valor or '')).casefold().split())


def _documento_chave(valor):
    texto = str(valor or '').strip()
    if not re.fullmatch(r'[0-9./-]+', texto):
        return None
    digitos = re.sub(r'[^0-9]', '', texto)
    if len(digitos) not in (11, 14) or len(set(digitos)) == 1:
        return None
    return digitos


def _cadastro_disponivel(registro):
    return registro.ativo is True and _nome_chave(registro.status) == 'ativo'


def sugerir_favorecido(documento_bancario, registros, *, cliente):
    """Sugere apenas identidade exata e única; nunca cria ou vincula registros.

    Considera colisões inclusive com inativos/bloqueados. O documento do
    banco é somente indício de identidade, sujeito à conferência humana.
    """
    doc = _documento_chave(documento_bancario)
    nome = _nome_chave(documento_bancario)
    nomes_validos = len(nome) >= 7 and len(nome.split()) >= 2
    candidatos = []
    for registro in registros:
        campo_doc = 'cpf_cnpj' if cliente else 'cnpj_cpf'
        aliases = [registro.nome, registro.nome_fantasia]
        if cliente:
            aliases.append(registro.razao_social)
        if doc:
            coincide = doc == _documento_chave(getattr(registro, campo_doc))
        else:
            coincide = nomes_validos and nome in {_nome_chave(a) for a in aliases if a}
        if coincide:
            candidatos.append(registro)
    if len(candidatos) != 1 or not _cadastro_disponivel(candidatos[0]):
        return None
    return candidatos[0].id


def consultar_cadastros_formulario_sf(extrato, dados, *, session=None):
    """Catálogos reais e sugestão direcional; somente leitura, sem autoflush.

    IDs de centros de custo nunca são inferidos pelo nome do favorecido.
    """
    from app.extensoes import db
    from app.cliente.cliente_model import Cliente
    from app.fornecedor.fornecedor_model import Fornecedor
    from app.financeiro.financeiro_model import CentroCusto

    if session is None:
        session = db.session
    with session.no_autoflush:
        clientes = session.query(
            Cliente.id, Cliente.nome, Cliente.nome_fantasia, Cliente.razao_social,
            Cliente.cpf_cnpj, Cliente.ativo, Cliente.status,
        ).order_by(Cliente.nome, Cliente.id).all()
        fornecedores = session.query(
            Fornecedor.id, Fornecedor.nome, Fornecedor.nome_fantasia,
            Fornecedor.cnpj_cpf, Fornecedor.ativo, Fornecedor.status,
        ).order_by(Fornecedor.nome, Fornecedor.id).all()
        centros = session.query(CentroCusto.id, CentroCusto.codigo, CentroCusto.nome).filter(
            CentroCusto.ativo.is_(True),
        ).order_by(CentroCusto.codigo, CentroCusto.id).all()

    credito = extrato.tipo_movimento == 'credito'
    dados.cliente_id = sugerir_favorecido(extrato.documento, clientes, cliente=True) if credito else None
    dados.fornecedor_id = sugerir_favorecido(extrato.documento, fornecedores, cliente=False) if not credito else None
    # Não expõe documentos fiscais no template: somente id e nome.
    return dict(
        clientes=[SimpleNamespace(id=r.id, nome=r.nome) for r in clientes if _cadastro_disponivel(r)],
        fornecedores=[SimpleNamespace(id=r.id, nome=r.nome) for r in fornecedores if _cadastro_disponivel(r)],
        centros_custo=centros,
    )

def referencia_bancaria_sf(extrato):
    """Referência derivada no servidor, independente das observações editáveis."""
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
    return '\n'.join(observacoes)

CAMPOS_EDITAVEIS_SF = (
    'data_vencimento', 'numero_documento', 'forma_pagamento',
    'cliente_id', 'fornecedor_id', 'centro_custo_id', 'observacoes',
)
FORMAS_PAGAMENTO_SF = frozenset((
    '', 'dinheiro', 'cartao_credito', 'cartao_debito', 'transferencia',
    'pix', 'boleto', 'cheque',
))


def normalizar_campos_formulario_sf(campos):
    """Somente os campos editáveis; representação estável para a prova de repetição."""
    if not isinstance(campos, dict) or set(campos) - set(CAMPOS_EDITAVEIS_SF):
        raise ValueError('Campos não autorizados no formulário bancário.')
    limites = dict(data_vencimento=10, numero_documento=50, forma_pagamento=50,
                   cliente_id=10, fornecedor_id=10, centro_custo_id=10, observacoes=4000)
    resultado = {}
    for campo in CAMPOS_EDITAVEIS_SF:
        valor = campos.get(campo, '')
        if not isinstance(valor, str) or '\x00' in valor or len(valor) > limites[campo]:
            raise ValueError(f'Campo inválido: {campo}.')
        resultado[campo] = valor.strip()
    if resultado['forma_pagamento'] not in FORMAS_PAGAMENTO_SF:
        raise ValueError('Forma de pagamento inválida.')
    return resultado


def validar_cadastros_gravacao_sf(session, campos):
    """Revalida cadastros oferecidos na prévia, inclusive o status de bloqueio."""
    from app.cliente.cliente_model import Cliente
    from app.fornecedor.fornecedor_model import Fornecedor
    from app.financeiro.lancamento_financeiro_service import _id

    with session.no_autoflush:
        for campo, modelo, nome in (
            ('cliente_id', Cliente, 'Cliente'),
            ('fornecedor_id', Fornecedor, 'Fornecedor'),
        ):
            identificador = _id(campos.get(campo), nome)
            if identificador is None:
                continue
            registro = session.query(modelo).filter_by(id=identificador).populate_existing().with_for_update().one_or_none()
            if registro is None or not _cadastro_disponivel(registro):
                raise ValueError(f'{nome} inexistente, inativo ou bloqueado.')
