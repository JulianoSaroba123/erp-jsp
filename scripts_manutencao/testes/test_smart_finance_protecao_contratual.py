"""E.14: proteção de estado final, sem alterações no financeiro."""
from decimal import Decimal
import pytest
from app.extensoes import db
from app.ordem_servico.ordem_servico_model import OrdemServico, OrdemServicoItem, ReconhecimentoReceitaOS
from app.ordem_servico.receita_etapas import estornar_etapa
from app.ordem_servico.receita_protecao_contratual import ContratoReceitaInvalido
from scripts_manutencao.testes.test_smart_finance_receita_service import registrar, snapshot
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio


def preparar(ids):
    e = registrar(ids)
    db.session.commit()
    return e.id


@pytest.mark.parametrize('desconto', ['10000.00', '12000.00'])
def test_reducao_valida(caso_jumirim_ficticio, desconto):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        preparar(ids)
        ordem = db.session.get(OrdemServico, ids['os'])
        ordem.valor_desconto = Decimal(desconto)
        db.session.commit()
        assert ordem.valor_total == Decimal('30000') - Decimal(desconto)


@pytest.mark.parametrize('mudanca', [
    {'valor_desconto': Decimal('12000.01')}, {'status': 'cancelada'},
    {'ativo': False}, {'tipo_os': 'operacional'},
])
def test_bloqueia_mudanca_incompativel(caso_jumirim_ficticio, mudanca):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        preparar(ids)
        antes = snapshot(ids)
        ordem = db.session.get(OrdemServico, ids['os'])
        for k,v in mudanca.items(): setattr(ordem,k,v)
        with pytest.raises(ContratoReceitaInvalido): db.session.commit()
        db.session.rollback()
        assert snapshot(ids) == antes
        assert ReconhecimentoReceitaOS.query.one().ativo


@pytest.mark.parametrize('modo', ['valor','excluir','inativar'])
def test_protege_edicao_direta_de_item(caso_jumirim_ficticio, modo):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        preparar(ids)
        item = OrdemServicoItem.query.filter_by(ordem_servico_id=ids['os']).one()
        item_id = item.id
        if modo == 'valor':
            item.valor_unitario = Decimal('17999.99'); item.calcular_total()
        elif modo == 'excluir': db.session.delete(item)
        else: item.ativo = False
        db.session.flush()
        with pytest.raises(ContratoReceitaInvalido): db.session.commit()
        db.session.rollback()
        item = db.session.get(OrdemServicoItem,item_id)
        assert item.ativo and item.valor_total == Decimal('30000')


def test_flush_intermediario_e_edicao_nao_financeira(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        preparar(ids)
        item = OrdemServicoItem.query.filter_by(ordem_servico_id=ids['os']).one()
        item.valor_unitario = Decimal('10000'); item.calcular_total()
        db.session.flush()
        item.valor_unitario = Decimal('35000'); item.calcular_total()
        db.session.flush()
        ordem = db.session.get(OrdemServico,ids['os'])
        db.session.expire(ordem,['servicos'])
        ordem.valor_servico = Decimal('35000')
        ordem.titulo = 'Edição permitida'
        db.session.commit()
        assert ordem.valor_total == Decimal('35000')
        assert ordem.titulo == 'Edição permitida'


@pytest.mark.parametrize('estornado',[False,True])
def test_exclusao_os_com_historico(caso_jumirim_ficticio, estornado):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        eid = preparar(ids)
        if estornado:
            estornar_etapa(os_id=ids['os'],etapa_id=eid,usuario='teste',motivo='Correção')
            db.session.commit()
        ordem = db.session.get(OrdemServico,ids['os'])
        with pytest.raises(ContratoReceitaInvalido,match='histórico'):
            ordem.delete()
        db.session.rollback()
        assert db.session.get(OrdemServico,ids['os']) is not None
        assert db.session.get(ReconhecimentoReceitaOS,eid).ativo is not estornado


def test_estorno_libera_reducao_e_preserva_historico(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        eid = preparar(ids)
        estornar_etapa(os_id=ids['os'],etapa_id=eid,usuario='teste',motivo='Correção')
        ordem = db.session.get(OrdemServico,ids['os'])
        ordem.valor_desconto = Decimal('20000')
        db.session.commit()
        assert ordem.valor_total == Decimal('10000')
        etapa = db.session.get(ReconhecimentoReceitaOS,eid)
        assert not etapa.ativo and etapa.valor == Decimal('18000')
        db.session.delete(etapa)
        with pytest.raises(ContratoReceitaInvalido,match='Histórico'): db.session.commit()
        db.session.rollback()
        assert db.session.get(ReconhecimentoReceitaOS,eid) is not None


def test_savepoint_nao_valida_estado_intermediario(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        preparar(ids)
        ordem = db.session.get(OrdemServico,ids['os'])
        with db.session.begin_nested():
            ordem.valor_desconto = Decimal('20000')
            db.session.flush()
        ordem.valor_desconto = Decimal('10000')
        db.session.commit()
        assert ordem.valor_total == Decimal('20000')
