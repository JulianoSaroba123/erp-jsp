"""SF11-P04D: aprovação do formulário compartilhado e rollback integral."""
from datetime import date
from decimal import Decimal

import pytest
from app.extensoes import db
from app.cliente.cliente_model import Cliente
from app.fornecedor.fornecedor_model import Fornecedor
from app.financeiro.financeiro_model import (
    CategoriaFinanceira as Cat, CentroCusto, ContaBancaria as C,
    ExtratoBancario as E, LancamentoFinanceiro as L,
    ConciliacaoBancariaItem as I, HistoricoFinanceiro,
)
from app.financeiro import smart_finance_operacao_service as sf
from app.financeiro.conciliacao_service import ConciliacaoInvalida
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio
from scripts_manutencao.testes.test_smart_finance_previa_ui import login, PATH
from scripts_manutencao.testes.test_sf11_formulario_compartilhado import Formulario

REVISAR = PATH + '/revisar'
DIA = date(2026, 12, 5)
VENCIMENTO = date(2026, 12, 10)
VALOR = Decimal('21.23')


def preparar(conta, natureza):
    credito = natureza == 'credito'
    cat = Cat(nome='Categoria P04D', tipo='receita' if credito else 'despesa', ativo=True)
    db.session.add(cat)
    db.session.flush()
    db.session.add(Cat(nome='Subcategoria P04D', tipo=cat.tipo, categoria_pai_id=cat.id, ativo=True))
    cliente = Cliente(nome='Cliente P04D', ativo=True, status='ativo')
    fornecedor = Fornecedor(nome='Fornecedor P04D', ativo=True, status='Ativo')
    bloqueado = Fornecedor(nome='Bloqueado P04D', ativo=True, status='Bloqueado')
    centro = CentroCusto(codigo='P04D', nome='Centro P04D', ativo=True)
    e = E(conta_bancaria_id=conta, descricao='Pix recebido' if credito else 'Pix enviado',
          documento=cliente.nome if credito else fornecedor.nome,
          identificador_externo='SF11-P04D-42', data_movimento=DIA,
          tipo_movimento=natureza, valor=VALOR, ativo=True, conciliado=False)
    db.session.add_all([cliente, fornecedor, bloqueado, centro, e])
    db.session.commit()
    campos = dict(data_vencimento=VENCIMENTO.isoformat(), numero_documento='NF-123',
                  forma_pagamento='pix', cliente_id=str(cliente.id) if credito else '',
                  fornecedor_id=str(fornecedor.id) if not credito else '',
                  centro_custo_id=str(centro.id), observacoes='Observação revisada')
    return e, campos, bloqueado.id


def estado(conta):
    db.session.expire_all()
    return (L.query.count(), I.query.count(), HistoricoFinanceiro.query.count(),
            db.session.get(C, conta).saldo_atual)


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
@pytest.mark.parametrize('natureza', ['debito', 'credito'])
def test_http_v11_grava_campos_e_preserva_banco(caso_jumirim_ficticio, natureza):
    app, ids = caso_jumirim_ficticio
    app.config.update(SMART_FINANCE_PREVIA_UI=True, SMART_FINANCE_APROVACAO_UI=True,
                      SMART_FINANCE_V11_UI=False)
    conta = ids['conta']
    with app.app_context():
        e, campos, bloqueado = preparar(conta, natureza)
        eid = e.id
        cliente_id = int(campos['cliente_id']) if campos['cliente_id'] else None
        fornecedor_id = int(campos['fornecedor_id']) if campos['fornecedor_id'] else None
        centro_id = int(campos['centro_custo_id'])
        client = app.test_client()
        login(client, 'admin_pr46')
        url = REVISAR + f'?conta_id={conta}&extrato_id={eid}'
        r = client.get(url)
        assert r.status_code == 200 and 'id="sf-formulario-v11"' not in r.get_data(as_text=True)
        with client.session_transaction() as sess:
            token = sess['_csrf_smart_finance_previa']
        post = dict(conta_id=str(conta), extrato_id=str(eid), csrf_smart_finance=token,
                    acao='criar_v11', conferido='sim', descricao='Título P04D revisado',
                    categoria='Categoria P04D', subcategoria='Subcategoria P04D', **campos)
        antes = estado(conta)
        assert client.post(REVISAR, data=post).status_code == 403
        app.config['SMART_FINANCE_V11_UI'] = True
        assert client.post(REVISAR, data=post).status_code == 400  # Sem prova da tela V1.1.
        r = client.get(url + '&visualizar_formulario=1')
        assert r.status_code == 200 and 'id="sf-formulario-v11"' not in r.get_data(as_text=True)
        assert client.post(REVISAR, data=post).status_code == 400
        r = client.get(url)
        html = r.get_data(as_text=True)
        assert r.status_code == 200 and 'Salvar e conciliar' in html
        trecho = html.split('<form method="POST" id="sf-formulario-v11"', 1)[1].split('</form>', 1)[0]
        f = Formulario(trecho)
        for nome in ('valor', 'tipo', 'status', 'data_lancamento', 'data_pagamento', 'conta_bancaria_id',
                     'valor_original', 'juros', 'multa', 'desconto', 'recorrente', 'frequencia'):
            assert 'disabled' in f.campos[nome]
        for nome in campos:
            assert 'disabled' not in f.campos[nome]
        assert estado(conta) == antes
        assert client.post(REVISAR, data={**post, 'csrf_smart_finance': 'errado'}).status_code == 400
        assert client.post(REVISAR, data={**post, 'valor': '999,99'}).status_code == 400
        assert client.post(REVISAR, data={**post, 'ordem_servico_id': '1'}).status_code == 400
        assert client.post(REVISAR, data={**post, 'acao': 'criar'}).status_code == 400
        for alteracao in (
            {'fornecedor_id': str(bloqueado)}, {'centro_custo_id': '2147483647'},
            {'forma_pagamento': 'invalida'}, {'data_vencimento': '2026-02-31'},
            {'subcategoria': 'Inexistente'}, {'conferido': 'nao'},
        ):
            r = client.post(REVISAR, data={**post, **alteracao})
            assert r.status_code == 303 and 'extrato_id=' in r.headers['Location']
            assert estado(conta) == antes and not db.session.get(E, eid).conciliado
        # O candidato pode surgir depois da abertura da revisão.
        candidato = L(descricao='Título encontrado depois', valor=VALOR,
                      tipo='conta_receber' if natureza == 'credito' else 'conta_pagar',
                      status='pendente', data_lancamento=DIA,
                      conta_bancaria_id=conta, ativo=True)
        db.session.add(candidato); db.session.commit()
        com_candidato = estado(conta)
        r = client.post(REVISAR, data=post)
        assert r.status_code == 303 and 'extrato_id=' in r.headers['Location']
        assert estado(conta) == com_candidato and not db.session.get(E, eid).conciliado
        candidato.ativo = False
        db.session.commit()
        antes = estado(conta)
        r = client.post(REVISAR, data=post)
        assert r.status_code == 303 and 'extrato_id=' not in r.headers['Location']
        db.session.expire_all()
        e = db.session.get(E, eid)
        l = db.session.get(L, e.lancamento_id)
        assert e.conciliado and l.sem_movimentacao_bancaria and l.origem == 'IMPORTACAO'
        assert l.tipo == ('conta_receber' if natureza == 'credito' else 'conta_pagar')
        assert l.status == ('recebido' if natureza == 'credito' else 'pago')
        assert l.valor == l.valor_original == VALOR
        assert l.data_lancamento == l.data_pagamento == DIA and l.data_vencimento == VENCIMENTO
        assert l.conta_bancaria_id == conta and l.centro_custo_id == centro_id
        assert l.cliente_id == cliente_id and l.fornecedor_id == fornecedor_id
        assert l.numero_documento == 'NF-123' and l.forma_pagamento == 'pix'
        assert l.descricao == post['descricao'] and l.categoria == post['categoria']
        assert l.subcategoria == post['subcategoria']
        assert 'Observação revisada' in l.observacoes and f'extrato #{eid}' in l.observacoes
        assert 'SF11-P04D-42' in l.observacoes
        item = I.query.filter_by(extrato_id=eid, lancamento_id=l.id, ativo=True).one()
        assert item.valor_conciliado == VALOR and 'Smart Finance V1.1' in item.observacoes
        depois = estado(conta)
        assert depois == (antes[0]+1, antes[1]+1, antes[2]+1, antes[3])
        assert 'extrato_id=' not in client.post(REVISAR, data=post).headers['Location']
        r = client.post(REVISAR, data={**post, 'numero_documento': 'NF-ALTERADA'})
        assert r.status_code == 303 and 'extrato_id=' in r.headers['Location']
        assert estado(conta) == depois and db.session.get(L, l.id).numero_documento == 'NF-123'


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_v11_rollback_depois_da_conciliacao(caso_jumirim_ficticio, monkeypatch):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        conta = ids['conta']
        e, campos, _ = preparar(conta, 'debito')
        eid = e.id
        params = dict(assinatura=sf.assinatura_extrato(e), acao='criar', conferido=True,
                      descricao='Título P04D', categoria='Categoria P04D',
                      subcategoria='Subcategoria P04D', campos_formulario=campos)
        antes = estado(conta)
        motor = sf.executar_conciliacao_bancaria
        def falhar(*args, **kwargs):
            motor(*args, **kwargs)
            raise RuntimeError('falha simulada P04D')
        with monkeypatch.context() as mp:
            mp.setattr(sf, 'executar_conciliacao_bancaria', falhar)
            with pytest.raises(RuntimeError, match='falha simulada P04D'):
                sf.aprovar_movimento(eid, 'teste', **params)
        assert estado(conta) == antes and not db.session.get(E, eid).conciliado
        r = sf.aprovar_movimento(eid, 'teste', **params)
        assert not r['ja_aprovado']
        assert sf.aprovar_movimento(eid, 'teste', **params)['ja_aprovado']
        with pytest.raises(ConciliacaoInvalida, match='já conciliado'):
            sf.aprovar_movimento(eid, 'teste', **{**params, 'campos_formulario': {**campos, 'observacoes': 'outra'}})
        assert estado(conta) == (antes[0]+1, antes[1]+1, antes[2]+1, antes[3])
