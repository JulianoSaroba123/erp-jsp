"""P1.03: prévia somente leitura em SQLite e PostgreSQL descartável."""
from datetime import date
from decimal import Decimal
from hashlib import sha256

import pytest
from sqlalchemy import event
from app.extensoes import db
from app.financeiro.financeiro_model import (
    ContaBancaria, ExtratoBancario, LancamentoFinanceiro, ConciliacaoBancariaItem,
)
from app.financeiro.extrato_importacao_service import ErroImportacaoExtrato, parse_arquivo, gerar_fingerprints
from app.financeiro.smart_finance_previa_service import prever_importacao, _preparar
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio


def csv(*linhas):
    return ('data,descricao,documento,valor,tipo\n' + '\n'.join(linhas) + '\n').encode('utf-8')


def ofx(*linhas):
    return ('<OFX><BANKTRANLIST>' + ''.join(
        f'<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261201<TRNAMT>{v}<FITID>{fid}<MEMO>{desc}</STMTTRN>'
        for v, fid, desc in linhas) + '</BANKTRANLIST></OFX>').encode('utf-8')


def parse(conteudo, nome, conta):
    return gerar_fingerprints(parse_arquivo(conteudo, nome).movimentos, conta_chave=str(conta))


def salvar(conta, m, *, fp=True, fid=None, ativo=True, conciliado=False, valor=None):
    e = ExtratoBancario(conta_bancaria_id=conta, data_movimento=m['data_movimento'],
        descricao=m['descricao'], documento=m['identificacao'],
        valor=m['valor'] if valor is None else valor, tipo_movimento=m['tipo_movimento'],
        fingerprint_importacao=m['fingerprint'] if fp else None,
        identificador_externo=fid, ativo=ativo, conciliado=conciliado)
    db.session.add(e)
    db.session.flush()
    return e.id


def estado(conta):
    E = ExtratoBancario
    return (
        db.session.query(E.id, E.valor, E.conciliado, E.ativo, E.lancamento_id,
            E.fingerprint_importacao, E.identificador_externo).order_by(E.id).all(),
        LancamentoFinanceiro.query.count(), ConciliacaoBancariaItem.query.count(),
        db.session.get(ContaBancaria, conta).saldo_atual,
    )


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_previa_leitura_e_isolamento_conta(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        conta = ids['conta']
        arquivo = csv('01/12/2026,Pix recebido,A,12.50,credito',
                      '01/12/2026,Compra,B,-7.25,debito',
                      '02/12/2026,Pix recebido,C,40,credito')
        m1, m2, m3 = parse(arquivo, 'teste.csv', conta)
        e1 = salvar(conta, m1, conciliado=True)
        e2 = salvar(conta, m2)
        outra = ContaBancaria(nome='Outra conta fictícia', tipo='conta_corrente', banco='Teste',
            saldo_inicial=Decimal('0.00'), saldo_atual=Decimal('0.00'), ativo=True, ativa=True)
        db.session.add(outra)
        db.session.flush()
        salvar(outra.id, m3)  # mesma chave, conta distinta
        db.session.commit()
        antes = estado(conta)
        engine = db.engine
        sess = db.session()
        def negar_escrita(conn, cursor, statement, parameters, context, executemany):
            assert statement.lstrip().upper().startswith('SELECT'), statement
        def negar_commit(session):
            raise AssertionError('Prévia não pode confirmar transação')
        event.listen(engine, 'before_cursor_execute', negar_escrita)
        event.listen(sess, 'before_commit', negar_commit)
        try:
            r = prever_importacao(arquivo, 'teste.csv', conta)
            assert prever_importacao(arquivo, 'teste.csv', conta) == r
        finally:
            event.remove(engine, 'before_cursor_execute', negar_escrita)
            event.remove(sess, 'before_commit', negar_commit)
        assert r['arquivo_sha256'] == sha256(arquivo).hexdigest()
        assert r['somente_previa'] is True and r['erros'] == []
        assert r['linhas_analisadas'] == 3
        assert [m['status_previa'] for m in r['movimentos']] == ['ja_conciliado', 'ja_importado', 'novo_candidato']
        assert [m['extrato_existente_id'] for m in r['movimentos']] == [e1, e2, None]
        assert r['resumo']['total_creditos'] == Decimal('52.50')
        assert r['resumo']['total_debitos'] == Decimal('7.25')
        assert r['resumo_por_status']['novo_candidato']['liquido'] == Decimal('40.00')
        assert estado(conta) == antes


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_conflitos_fitid_e_inativos(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        conta = ids['conta']
        arquivo = ofx(('10', 'f1', 'Pix A'), ('20', 'f2', 'Pix B'), ('30', 'f3', 'Pix C'),
                      ('40', 'rep', 'Pix D'), ('50', 'rep', 'Pix E'), ('60', 'f6', 'Pix F'))
        a,b,c,d,e,f = parse(arquivo, 'teste.ofx', conta)
        salvar(conta, a, fid='diferente')
        salvar(conta, a, fp=False, fid='f1')  # chaves apontam para registros distintos
        salvar(conta, b, fp=False, fid='f2', valor=Decimal('21.00'))
        salvar(conta, c, fid='f3', ativo=False)
        salvar(conta, f, fid='outro-fitid')
        db.session.commit()
        antes = estado(conta)
        r = prever_importacao(arquivo, 'teste.ofx', conta)
        assert [m['motivo'] for m in r['movimentos']] == [
            'chaves_em_conflito', 'dados_financeiros_divergentes', 'registro_inativo',
            'fitid_repetido_no_arquivo', 'fitid_repetido_no_arquivo', 'fingerprint_com_fitid_divergente']
        assert all(m['status_previa'] == 'revisao' and m['extrato_existente_id'] is None for m in r['movimentos'])
        assert r['resumo_por_status']['revisao']['movimentos'] == 6
        assert estado(conta) == antes


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_ocorrencias_legitimas_e_sobreposicao(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        conta = ids['conta']
        linha = '01/12/2026,Compra,LOJA,-20.40,debito'
        arquivo = csv(linha, linha)
        r = prever_importacao(arquivo, 'teste.csv', conta)
        assert len({m['fingerprint'] for m in r['movimentos']}) == 2
        assert all(m['status_previa'] == 'novo_candidato' for m in r['movimentos'])
        salvar(conta, r['movimentos'][0], conciliado=True)
        db.session.commit()
        r = prever_importacao(arquivo, 'teste.csv', conta)
        assert [m['motivo'] for m in r['movimentos']] == [
            'ocorrencia_sem_identidade_inequivoca', 'possivel_sobreposicao_sem_chave']
        # Mesmo dia/valor, descrições diferentes ou movimento legado sem chave:
        # ambos exigem revisão, não baixa nem descarte automático.
        r2 = prever_importacao(csv('01/12/2026,Outra compra,X,-20.40,debito'), 'teste.csv', conta)
        assert r2['movimentos'][0]['status_previa'] == 'revisao'


def test_valores_invalidos_e_erros_parser():
    arquivo = csv('01/12/2026,Pix,A,10.00,credito',
                  '01/12/2026,Pix,B,0,credito', '01/12/2026,Pix,C,1.001,credito',
                  '01/12/2026,Pix,D,NaN,credito', 'data-ruim,Pix,E,10,credito')
    _, movimentos, erros = _preparar(arquivo, 'teste.csv', 1)
    assert len(movimentos) == 1
    assert [e['linha'] for e in erros] == [3,4,5,6]


def test_arquivo_e_conta_invalidos():
    for conteudo,nome,conta in [(b'', 'teste.csv', 1), (b'x', 'teste.pdf', 1), (b'x', 'teste.csv', True)]:
        with pytest.raises(ErroImportacaoExtrato):
            _preparar(conteudo,nome,conta)
