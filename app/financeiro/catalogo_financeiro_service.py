"""Catálogo financeiro compartilhado (SF11-P02), exclusivamente consultivo.

O cadastro explícito prevalece sobre o histórico. Normalização de consulta
não altera títulos, não cria categorias nem autoriza gravação financeira.
"""
from app.financeiro.financeiro_compat import normalizar_tipo


def rotulo(valor):
    """Remove apenas espaços externos (inclusive tabulações)."""
    return str(valor or '').strip()


def chave(valor):
    """Não remove acentos, pontuação ou espaços internos."""
    return rotulo(valor).casefold()


def _natureza(tipo):
    natureza = normalizar_tipo(tipo)
    if natureza not in ('Receita', 'Despesa'):
        raise ValueError('Tipo financeiro inválido para catálogo.')
    return natureza


def _mesma_natureza(tipo, natureza):
    return normalizar_tipo(tipo) == natureza


def _ordenar(texto):
    return chave(texto), texto


def construir_catalogo(tipo, cadastradas, historico):
    """Retorna {categoria: [subcategorias]} sem efeitos colaterais.

    cadastradas: objetos com id, nome, tipo, ativo, categoria_pai_id.
    historico: tuplas (tipo, categoria, subcategoria) de títulos ativos.
    Pais duplicados normalizados são ambíguos e bloqueiam a chave.
    Filhos inativos também bloqueiam a respectiva chave de subcategoria.
    A categoria cadastrada não recebe filhos inventados pelo histórico.
    """
    natureza = _natureza(tipo)
    registros = [c for c in cadastradas if _mesma_natureza(c.tipo, natureza)]
    pais = {}
    filhos = {}
    for c in registros:
        k = chave(c.nome)
        if not k:
            continue
        if c.categoria_pai_id is None:
            pais.setdefault(k, []).append(c)
        else:
            filhos.setdefault(c.categoria_pai_id, {}).setdefault(k, []).append(c)

    opcoes = {}
    for k, grupo in pais.items():
        # Falha fechada em cadastros ambíguos, inclusive ativo + inativo.
        if len(grupo) != 1 or not grupo[0].ativo:
            continue
        pai = grupo[0]
        subs = [
            rotulo(g[0].nome)
            for g in filhos.get(pai.id, {}).values()
            if len(g) == 1 and g[0].ativo
        ]
        opcoes[rotulo(pai.nome)] = sorted(subs, key=_ordenar)

    legado = {}
    for tipo_h, cat, sub in historico:
        if not _mesma_natureza(tipo_h, natureza):
            continue
        cat, sub = rotulo(cat), rotulo(sub)
        k = chave(cat)
        if not k or k in pais:
            continue
        grupo = legado.setdefault(k, (set(), {}))
        grupo[0].add(cat)
        if sub:
            grupo[1].setdefault(chave(sub), set()).add(sub)

    for nomes, subgrupos in legado.values():
        nome = min(nomes, key=_ordenar)
        subs = [min(g, key=_ordenar) for g in subgrupos.values()]
        opcoes[nome] = sorted(subs, key=_ordenar)
    return dict(sorted(opcoes.items(), key=lambda par: _ordenar(par[0])))


def consultar_catalogo(tipo, *, session=None):
    """Consulta as fontes existentes sem flush, commit ou alterações."""
    from app.extensoes import db
    from app.financeiro.financeiro_model import CategoriaFinanceira, LancamentoFinanceiro

    _natureza(tipo)
    if session is None:
        session = db.session
    with session.no_autoflush:
        cadastradas = session.query(CategoriaFinanceira).all()
        historico = (
            session.query(LancamentoFinanceiro.tipo, LancamentoFinanceiro.categoria,
                          LancamentoFinanceiro.subcategoria)
            .filter(LancamentoFinanceiro.ativo.is_(True),
                    LancamentoFinanceiro.categoria.isnot(None))
            .distinct().all()
        )
        return construir_catalogo(tipo, cadastradas, historico)


def resolver_classificacao(catalogo, categoria, subcategoria=None):
    """Resolve um par permitido para seus rótulos canônicos de consulta.

    Não grava nada. Subcategoria opcional; se informada, pertence ao pai.
    """
    k = chave(categoria)
    pais = [nome for nome in catalogo if chave(nome) == k]
    if not k or len(pais) != 1:
        raise ValueError('Categoria inválida ou ambígua.')
    pai = pais[0]
    sk = chave(subcategoria)
    if not sk:
        return pai, None
    subs = [nome for nome in catalogo[pai] if chave(nome) == sk]
    if len(subs) != 1:
        raise ValueError('Subcategoria inválida ou ambígua para a categoria.')
    return pai, subs[0]
