"""SF11-P04B: projeção bancária e prévia HTTP sem efeitos financeiros."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from app.extensoes import db
from app.financeiro.financeiro_model import (
    ContaBancaria as C, ExtratoBancario as E, LancamentoFinanceiro as L,
    ConciliacaoBancariaItem as I, HistoricoFinanceiro,
)
from app.financeiro.smart_finance_formulario_service import montar_dados_formulario_sf, sugerir_favorecido
from app.cliente.cliente_model import Cliente
from app.fornecedor.fornecedor_model import Fornecedor
from app.financeiro.financeiro_model import CentroCusto
from scripts_manutencao.testes.test_sf11_formulario_compartilhado import Formulario
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio
from scripts_manutencao.testes.test_smart_finance_previa_ui import login, PATH
from scripts_manutencao.testes.test_smart_finance_sugestoes import historico

REVISAR = PATH + '/revisar'


def extrato(**alteracoes):
    campos = dict(id=9, ativo=True, conciliado=False, lancamento_id=None,
                  tipo_movimento='debito', data_movimento=date(2026, 12, 5),
                  conta_bancaria_id=13, valor=Decimal('1234.56'),
                  descricao='Pix enviado', documento='Posto Skay',
                  identificador_externo='BANCO-42')
    campos.update(alteracoes)
    return SimpleNamespace(**campos)


@pytest.mark.parametrize('natureza,tipo,status', [
    ('debito', 'conta_pagar', 'pago'),
    ('credito', 'conta_receber', 'recebido'),
])
def test_projecao_deriva_campos_e_preserva_origem(natureza, tipo, status):
    e = extrato(tipo_movimento=natureza)
    catalogo = {'Combustível': ['Veículos']}
    sugestao = dict(status='sugerida', descricao='Compra revisada',
                   categoria=' combustível ', subcategoria='VEÍCULOS')
    antes = vars(e).copy()
    d = montar_dados_formulario_sf(e, sugestao, catalogo, descricao_padrao='Original')
    assert not hasattr(d, 'id')
    assert (d.tipo, d.status, d.valor_formatado) == (tipo, status, 'R$ 1.234,56')
    assert d.valor_original == e.valor and d.juros == d.multa == d.desconto == 0
    assert d.data_lancamento == d.data_pagamento == d.data_vencimento == e.data_movimento
    assert d.conta_bancaria_id == e.conta_bancaria_id
    assert (d.categoria, d.subcategoria) == ('Combustível', 'Veículos')
    assert d.descricao == 'Compra revisada' and d.forma_pagamento == 'pix'
    assert d.numero_documento == 'BANCO-42'
    assert 'extrato #9' in d.observacoes and 'Posto Skay' in d.observacoes
    assert d.cliente_id is d.fornecedor_id is d.centro_custo_id is None
    assert not d.recorrente and d.frequencia is None
    assert vars(e) == antes and catalogo == {'Combustível': ['Veículos']}


@pytest.mark.parametrize('descricao,forma', [
    ('Pagamento boleto', 'boleto'),
    ('Compra cartão de crédito', 'cartao_credito'),
    ('Compra cartão de débito', 'cartao_debito'),
    ('Pix boleto', None),
    ('Pagamento genérico', None),
])
def test_sugestoes_sem_evidencia_ou_classificacao_invalida(descricao, forma):
    e = extrato(descricao=descricao, identificador_externo='X' * 51)
    d = montar_dados_formulario_sf(e, dict(status='sugerida', categoria='Materiais',
        subcategoria='Inativa'), {'Materiais': ['Consumo']}, descricao_padrao='Original')
    assert d.forma_pagamento == forma
    assert d.categoria is d.subcategoria is None
    assert d.numero_documento is None and 'X' * 51 in d.observacoes
    assert d.descricao == 'Original'


@pytest.mark.parametrize('alteracoes', [
    {'valor': Decimal('0')}, {'valor': Decimal('1.001')},
    {'tipo_movimento': 'outro'}, {'conciliado': True},
    {'lancamento_id': 15}, {'ativo': False},
])
def test_extrato_invalido_nao_gera_previa(alteracoes):
    with pytest.raises(ValueError):
        montar_dados_formulario_sf(extrato(**alteracoes), {}, {}, descricao_padrao='Original')


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_previa_http_sem_gravacao_e_prioridade_do_titulo(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    app.config.update(SMART_FINANCE_PREVIA_UI=True, SMART_FINANCE_APROVACAO_UI=True)
    conta = ids['conta']
    with app.app_context():
        historico(conta, 'Posto Skay', 'Combustível')
        fornecedor = Fornecedor(nome='Posto Skay', ativo=True, status='Ativo')
        bloqueado = Fornecedor(nome='Fornecedor bloqueado SF11', ativo=True, status='Bloqueado')
        cliente = Cliente(nome='Cliente SF11 ativo', ativo=True, status='ativo')
        centro = CentroCusto(codigo='SF11-C', nome='Centro SF11 ativo', ativo=True)
        inativo = CentroCusto(codigo='SF11-I', nome='Centro SF11 inativo', ativo=False)
        db.session.add_all([fornecedor, bloqueado, cliente, centro, inativo])
        e = E(conta_bancaria_id=conta, data_movimento=date(2026, 12, 5),
              descricao='Pix enviado', documento='Posto Skay', valor=Decimal('21.00'),
              tipo_movimento='debito', ativo=True, conciliado=False)
        especial = E(conta_bancaria_id=conta, data_movimento=date(2026, 12, 5),
              descricao='Estorno', valor=Decimal('22.00'), tipo_movimento='credito',
              ativo=True, conciliado=False)
        db.session.add_all([e, especial]); db.session.commit()
        eid, sid, fid = e.id, especial.id, fornecedor.id
        def estado():
            return (L.query.count(), E.query.count(), I.query.count(),
                    HistoricoFinanceiro.query.count(), db.session.get(C, conta).saldo_atual)
        client = app.test_client()
        login(client, 'admin_pr46')
        antes = estado()
        sql_gravacao = []
        def observar(conn, cursor, statement, parameters, context, executemany):
            if statement.strip().upper().startswith(('INSERT ', 'UPDATE ', 'DELETE ')):
                sql_gravacao.append(statement)
        engine = db.engine
        event.listen(engine, 'before_cursor_execute', observar)
        try:
            url = REVISAR + f'?conta_id={conta}&extrato_id={eid}'
            legado = client.get(url)
            assert legado.status_code == 200
            assert 'Visualizar formulário compartilhado' in legado.get_data(as_text=True)
            r = client.get(url + '&visualizar_formulario=1')
            html = r.get_data(as_text=True)
            assert r.status_code == 200 and 'no-store' in r.headers['Cache-Control']
            assert '<fieldset id="sf-formulario-compartilhado-previa">' in html
            trecho = html.split('<fieldset id="sf-formulario-compartilhado-previa">', 1)[1].split('</fieldset>', 1)[0]
            f = Formulario(trecho)
            assert not f.forms
            assert f.selecionados['categoria'] == 'Combustível'
            assert f.selecionados['subcategoria'] == 'Teste'
            assert f.selecionados['fornecedor_id'] == str(fid)
            assert 'cliente_id' not in f.selecionados
            assert 'Cliente SF11 ativo' in trecho and 'Centro SF11 ativo' in trecho
            assert 'Fornecedor bloqueado SF11' not in trecho and 'Centro SF11 inativo' not in trecho
            for nome in ('tipo', 'valor', 'status', 'data_lancamento', 'data_pagamento',
                         'conta_bancaria_id', 'recorrente', 'valor_original', 'juros', 'multa', 'desconto'):
                assert 'disabled' in f.campos[nome]
            for nome in ('categoria', 'subcategoria', 'descricao', 'forma_pagamento',
                         'fornecedor_id', 'cliente_id', 'centro_custo_id', 'data_vencimento'):
                assert 'disabled' not in f.campos[nome]
            assert 'sf-catalogo-compartilhado' in html
            assert 'R$ 21,00' in html and 'Combustível' in html
            assert 'Pix enviado - Posto Skay' in html
            assert f'Referência bancária: extrato #{eid}' in html
            assert 'name="acao" value="criar"' not in html
            assert 'name="conferido"' not in html
            r = client.get(REVISAR + f'?conta_id={conta}&extrato_id={sid}&visualizar_formulario=1')
            assert r.status_code == 200
            assert 'Movimento especial' in r.get_data(as_text=True)
            assert 'sf-formulario-compartilhado-previa' not in r.get_data(as_text=True)
            assert not sql_gravacao
            assert estado() == antes
        finally:
            event.remove(engine, 'before_cursor_execute', observar)
        l = L(descricao='Título existente', valor=Decimal('21.00'), tipo='conta_pagar',
              status='pendente', data_lancamento=date(2026,12,5),
              conta_bancaria_id=conta, ativo=True)
        db.session.add(l); db.session.commit()
        antes = estado()
        r = client.get(url + '&visualizar_formulario=1')
        html = r.get_data(as_text=True)
        assert r.status_code == 200
        assert 'Título existente' in html and 'Criação bloqueada' in html
        assert 'sf-formulario-compartilhado-previa' not in html
        assert estado() == antes and not db.session.get(E, eid).conciliado
        app.config['SMART_FINANCE_APROVACAO_UI'] = False
        assert client.get(url + '&visualizar_formulario=1').status_code == 403


def cadastro(id=1, **mudancas):
    campos = dict(id=id, nome='Posto Skay', nome_fantasia='Posto Teste',
                  razao_social='Empresa Teste Ltda', cpf_cnpj='123.456.789-09',
                  cnpj_cpf='123.456.789-09', ativo=True, status='Ativo')
    campos.update(mudancas)
    return SimpleNamespace(**campos)


@pytest.mark.parametrize('documento,cliente,esperado', [
    (' POSTO  SKAY ', False, 1),
    ('Posto Teste', False, 1),
    ('Empresa Teste Ltda', True, 1),
    ('12345678909', True, 1),
    ('123.456.789-09', False, 1),
    ('Skay', False, None),
    ('Posto', False, None),
    ('Posto Skay Ltda', False, None),
    ('Pósto Skay', False, None),
    ('', True, None),
    ('123***78909', True, None),
])
def test_identidade_exata_sem_aproximacao(documento, cliente, esperado):
    assert sugerir_favorecido(documento, [cadastro()], cliente=cliente) == esperado


@pytest.mark.parametrize('registros', [
    [cadastro(ativo=False)],
    [cadastro(status='bloqueado')],
    [cadastro(), cadastro(2)],
    [cadastro(), cadastro(2, ativo=False)],
])
def test_identidade_ambigua_ou_indisponivel_sem_sugestao(registros):
    assert sugerir_favorecido('Posto Skay', registros, cliente=False) is None
