"""SF11-P02: catálogo sem escrita, normalização e precedência."""
from types import SimpleNamespace

import pytest

from app.financeiro.catalogo_financeiro_service import (
    construir_catalogo, consultar_catalogo, resolver_classificacao,
)


def cat(id, nome, tipo='despesa', ativo=True, pai=None):
    return SimpleNamespace(id=id, nome=nome, tipo=tipo, ativo=ativo,
                           categoria_pai_id=pai)


def test_normalizacao_historica_sem_mutacao():
    historico = [
        ('conta_pagar', '\tDespesas Operacionais', 'Alimentação'),
        ('despesa', 'despesas operacionais ', ' alimentação\t'),
        ('conta_pagar', 'Despesas Operacionais', 'Combustível'),
        ('receita', 'Serviços', 'Locação'),
        ('despesa', '', 'Sem pai'),
    ]
    antes = list(historico)
    esperado = {'Despesas Operacionais': ['Alimentação', 'Combustível']}
    assert construir_catalogo('conta_pagar', [], historico) == esperado
    assert construir_catalogo('despesa', [], reversed(historico)) == esperado
    assert historico == antes
    assert construir_catalogo('conta_receber', [], historico) == {'Serviços': ['Locação']}


def test_cadastro_prevalece_e_nao_ressuscita_inativos():
    cadastro = [
        cat(1, 'Material'),
        cat(2, 'Cabos', pai=1),
        cat(3, 'Antigo', ativo=False, pai=1),
        cat(4, 'Bloqueado', ativo=False),
        cat(5, 'Outro', tipo='receita'),
        cat(6, 'Sem pai', pai=999),
        cat(7, 'Filho de outra natureza', tipo='receita', pai=1),
        cat(8, 'Nova categoria'),
    ]
    historico = [
        ('conta_pagar', ' material ', 'Inventado'),
        ('despesa', 'Material', 'Antigo'),
        ('despesa', 'BLOQUEADO', 'Legado'),
        ('despesa', 'Outros custos', 'Diversos'),
    ]
    assert construir_catalogo('conta_pagar', cadastro, historico) == {
        'Material': ['Cabos'], 'Nova categoria': [], 'Outros custos': ['Diversos'],
    }
    assert construir_catalogo('receita', cadastro, historico) == {'Outro': []}


def test_cadastros_ambiguos_bloqueiam_fallback():
    cadastro = [
        cat(1, 'Material'), cat(2, ' material ', ativo=False),
        cat(3, 'Ferramentas'), cat(4, 'Locação', pai=3),
        cat(5, 'locação', pai=3),
    ]
    historico = [('despesa', 'Material', 'Cabos'),
                 ('despesa', 'Ferramentas', 'Locação')]
    assert construir_catalogo('despesa', cadastro, historico) == {'Ferramentas': []}


def test_nao_merge_acentos_ou_significados():
    historico = [('despesa', 'Mão de obra', 'Direta'),
                 ('despesa', 'Mao de obra', 'Indireta'),
                 ('despesa', 'Custo direto', None),
                 ('despesa', 'Custo Direto Variável', None)]
    assert len(construir_catalogo('despesa', [], historico)) == 4


def test_resolve_par_canonico_e_valida_pai():
    catalogo = {'Material': ['Cabos'], 'Veículos': ['Combustível']}
    assert resolver_classificacao(catalogo, ' material\t', 'CABOS') == ('Material', 'Cabos')
    assert resolver_classificacao(catalogo, 'Material') == ('Material', None)
    with pytest.raises(ValueError, match='Subcategoria'):
        resolver_classificacao(catalogo, 'Material', 'Combustível')
    with pytest.raises(ValueError, match='Categoria'):
        resolver_classificacao(catalogo, 'Inexistente')
    with pytest.raises(ValueError, match='Tipo'):
        construir_catalogo('transferencia', [], [])


def test_consulta_sem_flush_commit_rollback():
    # Usa o contrato da sessão para demonstrar que apenas SELECTs são pedidos.
    from app.financeiro.financeiro_model import CategoriaFinanceira, LancamentoFinanceiro

    class Query:
        def __init__(self, linhas):
            self.linhas = linhas

        def filter(self, *args):
            return self

        def distinct(self):
            return self

        def all(self):
            return self.linhas

    class Sessao:
        dentro = False

        @property
        def no_autoflush(self):
            from contextlib import contextmanager

            @contextmanager
            def guarda():
                self.dentro = True
                try:
                    yield
                finally:
                    self.dentro = False
            return guarda()

        def query(self, *campos):
            assert self.dentro
            if len(campos) == 1 and campos[0] is CategoriaFinanceira:
                return Query([cat(1, 'Material')])
            assert len(campos) == 3
            assert campos[0] is LancamentoFinanceiro.tipo
            return Query([('despesa', 'Material', 'Ignorado'),
                          ('conta_pagar', 'Veículos', 'Combustível')])

        def __getattr__(self, nome):
            raise AssertionError('Operação inesperada: ' + nome)

    sessao = Sessao()
    assert consultar_catalogo('conta_pagar', session=sessao) == {
        'Material': [], 'Veículos': ['Combustível'],
    }
    assert not sessao.dentro
