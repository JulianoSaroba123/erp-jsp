"""Interface de prévia: acesso, CSRF, renderização e ausência de gravações."""
from io import BytesIO
import pytest
from sqlalchemy import event
from app.extensoes import db
from app.financeiro.financeiro_model import ContaBancaria, ExtratoBancario as E, LancamentoFinanceiro as L, ConciliacaoBancariaItem as I
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio
from scripts_manutencao.testes.test_smart_finance_sugestoes import historico

PATH = '/financeiro/conciliacao-bancaria/smart-finance'

def login(client, usuario):
    r = client.post('/auth/login', data={'identificador': usuario, 'senha': 'SenhaPr46Teste!'})
    assert r.status_code == 302 and '/auth/login' not in (r.headers.get('Location') or '')


def test_acesso_e_csrf(caso_jumirim_ficticio):
    from app.auth.usuario_model import Usuario
    app, ids = caso_jumirim_ficticio
    path = PATH + '?conta_id=' + str(ids['conta'])
    # A fixture mantém um app_context aberto. Isolar g/current_user por cliente.
    with app.app_context():
        admin = app.test_client()
        login(admin, 'admin_pr46')
        esperado = str(Usuario.query.filter_by(usuario='admin_pr46').one().id)
        with admin.session_transaction() as sess:
            assert sess.get('_user_id') == esperado
        app.config['SMART_FINANCE_PREVIA_UI'] = False
        assert admin.get(path).status_code == 403
        app.config['SMART_FINANCE_PREVIA_UI'] = True
        assert admin.post(PATH, data={'conta_id': str(ids['conta'])}).status_code == 400
        assert admin.get(path).status_code == 200
        assert admin.post(PATH, data={'conta_id': str(ids['conta']), 'csrf_smart_finance': 'invalido'}).status_code == 400
        assert admin.get(PATH + '?conta_id=999999').status_code == 404
    with app.app_context():
        comum = app.test_client()
        login(comum, 'comum_pr46')
        esperado = str(Usuario.query.filter_by(usuario='comum_pr46').one().id)
        with comum.session_transaction() as sess:
            assert sess.get('_user_id') == esperado
        assert comum.get(path).status_code == 403
        assert comum.post(PATH, data={'conta_id': str(ids['conta'])}).status_code == 403


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_previa_http_consultiva(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    app.config['SMART_FINANCE_PREVIA_UI'] = True
    conta = ids['conta']
    with app.app_context():
        historico(conta, 'Posto Skay', 'Combustível')
        db.session.commit()
        def estado():
            return L.query.count(), E.query.count(), I.query.count(), db.session.get(ContaBancaria, conta).saldo_atual
        antes = estado()
        engine = db.engine
    client = app.test_client()
    login(client, 'admin_pr46')
    r = client.get(PATH + '?conta_id=' + str(conta))
    assert r.status_code == 200 and b'Analisar extrato' in r.data
    assert 'no-store' in r.headers['Cache-Control']
    with client.session_transaction() as sess:
        token = sess['_csrf_smart_finance_previa']
    arquivo = b'data,descricao,documento,valor,tipo\n05/12/2026,Pix enviado,Posto Skay,-21.00,debito\n'
    def negar_gravacao(conn, cursor, statement, parameters, context, executemany):
        assert statement.lstrip().upper().startswith('SELECT'), statement
    event.listen(engine, 'before_cursor_execute', negar_gravacao)
    try:
        r = client.post(PATH, data={'conta_id': str(conta), 'csrf_smart_finance': token,
                     'arquivo': (BytesIO(arquivo), 'teste.csv')})
    finally:
        event.remove(engine, 'before_cursor_execute', negar_gravacao)
    assert r.status_code == 200
    assert 'Combustível' in r.get_data(as_text=True)
    assert 'Novo candidato' in r.get_data(as_text=True)
    assert 'no-store' in r.headers['Cache-Control']
    with app.app_context():
        assert estado() == antes
