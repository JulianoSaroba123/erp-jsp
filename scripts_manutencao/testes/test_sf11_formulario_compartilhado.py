"""SF11-P04A: contrato dos campos compartilhados e ações manuais."""
from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape


CAMPOS = {
    'descricao', 'valor', 'tipo', 'valor_original', 'juros', 'multa',
    'desconto', 'categoria', 'subcategoria', 'status', 'data_lancamento',
    'data_vencimento', 'data_pagamento', 'numero_documento', 'forma_pagamento',
    'cliente_id', 'fornecedor_id', 'conta_bancaria_id', 'centro_custo_id',
    'recorrente', 'frequencia', 'observacoes',
}


class Formulario(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.forms = []
        self.campos = {}
        self.selecionados = {}
        self.select = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'form':
            self.forms.append(a)
        if tag in ('input', 'select', 'textarea') and 'name' in a:
            nome = a['name']
            assert nome not in self.campos, f'Campo duplicado: {nome}'
            self.campos[nome] = a
        if tag == 'select':
            self.select = a.get('name')
        if tag == 'option' and self.select and 'selected' in a:
            assert self.select not in self.selecionados
            self.selecionados[self.select] = a.get('value')

    def handle_endtag(self, tag):
        if tag == 'select':
            self.select = None


@pytest.fixture
def ambiente():
    raiz = Path(__file__).resolve().parents[2]
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({'base.html': '{% block title %}{% endblock %}{% block content %}{% endblock %}'}),
            FileSystemLoader(raiz / 'app' / 'financeiro' / 'templates'),
        ]),
        autoescape=select_autoescape(['html']),
    )
    env.globals.update(
        now=lambda: date(2026, 12, 11),
        url_for=lambda endpoint, **kw: '/' + endpoint + ('/' + str(kw['id']) if 'id' in kw else ''),
    )
    return env


def contexto():
    return dict(
        clientes=[SimpleNamespace(id=11, nome='Cliente teste')],
        fornecedores=[SimpleNamespace(id=12, nome='Fornecedor teste')],
        contas_bancarias=[SimpleNamespace(id=13, nome='Banco teste', saldo_formatado='R$ 0,00')],
        centros_custo=[SimpleNamespace(id=14, codigo='01', nome='Operacional')],
    )


def dados():
    return dict(
        descricao='Material <script>alert(1)</script>',
        valor_formatado='R$ 120,00', valor_original=Decimal('115.00'),
        juros=Decimal('5.00'), multa=Decimal('0'), desconto=Decimal('0'),
        tipo='conta_pagar', categoria='Materiais', subcategoria='Consumo',
        status='pago', data_lancamento=date(2026, 12, 5),
        data_vencimento=date(2026, 12, 6), data_pagamento=date(2026, 12, 5),
        numero_documento='NF42', forma_pagamento='pix', cliente_id=None,
        fornecedor_id=12, conta_bancaria_id=13, centro_custo_id=14,
        recorrente=False, frequencia=None, observacoes='Observação <teste>',
    )


def test_novo_preserva_acao_e_campos(ambiente):
    html = ambiente.get_template('financeiro/form_lancamento.html').render(**contexto())
    f = Formulario(html)
    assert len(f.forms) == 1
    assert f.forms[0]['action'] == '/financeiro.criar_lancamento'
    assert f.forms[0]['method'] == 'POST'
    assert set(f.campos) == CAMPOS
    assert f.campos['descricao']['value'] == ''
    assert f.campos['data_lancamento']['value'] == '2026-12-11'
    assert f.selecionados['status'] == 'pendente'
    assert 'D25F01_COMPOSICAO_FINANCEIRA' in html


def test_edicao_preserva_identidade_valores_e_campos(ambiente):
    html = ambiente.get_template('financeiro/form_lancamento.html').render(
        lancamento=SimpleNamespace(id=42, **dados()), **contexto(),
    )
    f = Formulario(html)
    assert len(f.forms) == 1
    assert f.forms[0]['action'] == '/financeiro.atualizar_lancamento/42'
    assert set(f.campos) == CAMPOS
    assert f.campos['valor']['value'] == 'R$ 120,00'
    assert f.campos['valor_original']['value'] == 'R$ 115,00'
    assert f.campos['data_pagamento']['value'] == '2026-12-05'
    assert f.selecionados['tipo'] == 'conta_pagar'
    assert f.selecionados['status'] == 'pago'
    assert f.selecionados['forma_pagamento'] == 'pix'
    assert f.selecionados['fornecedor_id'] == '12'
    assert f.selecionados['conta_bancaria_id'] == '13'
    assert f.selecionados['centro_custo_id'] == '14'
    assert '<script>alert(1)</script>' not in html
    assert 'Observação &lt;teste&gt;' in html


def test_campos_aceitam_dados_sem_identidade_e_sem_rota(ambiente):
    # Dados de apresentação não precisam de id nem de um objeto ORM.
    html = ambiente.get_template('financeiro/_campos_lancamento.html').render(
        dados=SimpleNamespace(**dados()), **contexto(),
    )
    f = Formulario(html)
    assert not f.forms
    assert set(f.campos) == CAMPOS
    assert f.campos['descricao']['value'] == dados()['descricao']
    assert f.campos['valor']['value'] == 'R$ 120,00'
    assert f.campos['data_vencimento']['value'] == '2026-12-06'
    assert f.selecionados['tipo'] == 'conta_pagar'
    assert f.selecionados['status'] == 'pago'
    assert f.selecionados['fornecedor_id'] == '12'
    assert '<script>alert(1)</script>' not in html


def test_dados_avulsos_nao_ativam_preenchimento_na_rota_manual(ambiente):
    html = ambiente.get_template('financeiro/form_lancamento.html').render(
        dados=SimpleNamespace(**dados()), **contexto(),
    )
    f = Formulario(html)
    assert f.forms[0]['action'] == '/financeiro.criar_lancamento'
    assert f.campos['descricao']['value'] == ''
    assert f.selecionados['status'] == 'pendente'
