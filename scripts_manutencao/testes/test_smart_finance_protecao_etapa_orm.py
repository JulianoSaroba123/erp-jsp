"""E.14: reproducao da alteracao direta de reconhecimento ja persistido."""
from datetime import date, datetime
from decimal import Decimal
import pytest
from app.extensoes import db
from app.ordem_servico.ordem_servico_model import ReconhecimentoReceitaOS
from app.ordem_servico.receita_protecao_contratual import ContratoReceitaInvalido
from app.ordem_servico.receita_etapas import estornar_etapa
from scripts_manutencao.testes.test_smart_finance_receita_service import (
    banco_pr46, caso_jumirim_ficticio, registrar,
)


def test_bloqueia_aumento_direto_de_etapa_acima_do_contrato(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        etapa = registrar(ids, valor='18000.00')
        db.session.commit()
        eid = etapa.id
        etapa.valor = Decimal('30000.01')
        try:
            with pytest.raises(ContratoReceitaInvalido):
                db.session.commit()
        finally:
            db.session.rollback()
        assert db.session.get(ReconhecimentoReceitaOS, eid).valor == Decimal('18000.00')


@pytest.mark.parametrize('mudanca', [
    {'valor': Decimal('17000.00')}, {'descricao': 'Alteração indevida'},
    {'data_competencia': date(2026, 9, 18)}, {'usuario': 'outro'},
    {'chave_operacao': 'outra-chave'}, {'ordem_servico_id': 999999},
    {'ativo': False}, {'motivo_estorno': 'Sem estorno'},
    {'ativo': False, 'usuario_estorno': 'outro', 'motivo_estorno': 'Estorno direto',
     'data_estorno': datetime(2026, 9, 19, 12)},
])
def test_bloqueia_edicao_direta_do_historico(caso_jumirim_ficticio, mudanca):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        e = registrar(ids); db.session.commit(); eid = e.id
        def dados(etapa):
            return tuple(getattr(etapa, c.key) for c in etapa.__table__.columns)
        antes = dados(e)
        for campo, valor in mudanca.items(): setattr(e, campo, valor)
        with pytest.raises(ContratoReceitaInvalido): db.session.flush()
        db.session.rollback()
        assert dados(db.session.get(ReconhecimentoReceitaOS, eid)) == antes


@pytest.mark.parametrize('mudanca', [{'ativo': True}, {'motivo_estorno': 'Reescrito'}])
def test_estorno_legitimo_e_historico_imutavel(caso_jumirim_ficticio, mudanca):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        e = registrar(ids); db.session.commit(); eid = e.id
        estornar_etapa(os_id=ids['os'], etapa_id=eid, usuario='revisor', motivo='Original')
        db.session.commit()
        e = db.session.get(ReconhecimentoReceitaOS, eid)
        assert not e.ativo and e.motivo_estorno == 'Original'
        for campo, valor in mudanca.items(): setattr(e, campo, valor)
        with pytest.raises(ContratoReceitaInvalido): db.session.commit()
        db.session.rollback()
        e = db.session.get(ReconhecimentoReceitaOS, eid)
        assert not e.ativo and e.motivo_estorno == 'Original'


def test_estorno_revertido_nao_deixa_autorizacao(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        e = registrar(ids); db.session.commit(); eid = e.id
        estornar_etapa(os_id=ids['os'], etapa_id=eid, usuario='revisor', motivo='Reverter')
        db.session.rollback()
        e = db.session.get(ReconhecimentoReceitaOS, eid)
        assert e.ativo and e.motivo_estorno is None
        e.ativo = False
        with pytest.raises(ContratoReceitaInvalido): db.session.commit()
        db.session.rollback()
        assert db.session.get(ReconhecimentoReceitaOS, eid).ativo
