"""E.13: serviço de etapas sem interface, sem efeitos financeiros."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import pytest
from app.extensoes import db
from app.ordem_servico.ordem_servico_model import OrdemServico, ReconhecimentoReceitaOS
from app.ordem_servico.receita_etapas import (registrar_etapa, estornar_etapa,
    total_reconhecido_ativo, ReceitaEtapaInvalida)
from app.financeiro.financeiro_model import (ContaBancaria, LancamentoFinanceiro, ExtratoBancario,
    ConciliacaoBancariaItem, HistoricoFinanceiro)
from app.financeiro.financeiro_utils import gerar_lancamento_ordem_servico
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio


def registrar(ids, **kw):
    dados = dict(os_id=ids['os'], competencia=date(2026,9,17), descricao='Etapa A',
                 valor='18000.00', usuario='teste', chave='sf-etapa-1')
    dados.update(kw)
    return registrar_etapa(**dados)


def snapshot(ids):
    def linhas(model):
        return tuple(tuple(getattr(o,c.key) for c in model.__table__.columns)
                     for o in model.query.order_by(model.id).all())
    ordem = db.session.get(OrdemServico, ids['os'])
    return (tuple(linhas(m) for m in (ContaBancaria, LancamentoFinanceiro, ExtratoBancario,
                ConciliacaoBancariaItem, HistoricoFinanceiro)),
            tuple(getattr(ordem,c.key) for c in OrdemServico.__table__.columns),
            tuple(sorted((p.id,p.valor,p.pago,p.data_pagamento) for p in ordem.parcelas)))


def test_registro_estorno_independente_do_financeiro(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        gerar_lancamento_ordem_servico(db.session.get(OrdemServico,ids['os']))
        db.session.commit()
        antes = snapshot(ids)
        e = registrar(ids); eid = e.id
        assert registrar(ids).id == eid
        assert total_reconhecido_ativo(ids['os']) == Decimal('18000.00')
        registrar(ids, chave='sf-etapa-2', descricao='Etapa B', valor='12000')
        db.session.commit()
        assert total_reconhecido_ativo(ids['os']) == Decimal('30000.00')
        with pytest.raises(ReceitaEtapaInvalida, match='ultrapassa'):
            registrar(ids, chave='sf-etapa-3', descricao='Etapa C', valor='0.01')
        db.session.rollback()
        e = estornar_etapa(os_id=ids['os'], etapa_id=eid, usuario='revisor', motivo='Correção documentada')
        db.session.commit(); db.session.expire_all()
        e = db.session.get(ReconhecimentoReceitaOS,eid)
        assert not e.ativo and e.valor == Decimal('18000.00')
        assert e.data_competencia == date(2026,9,17) and e.usuario == 'teste'
        assert e.usuario_estorno == 'revisor' and e.motivo_estorno == 'Correção documentada' and e.data_estorno
        assert total_reconhecido_ativo(ids['os']) == Decimal('12000.00')
        with pytest.raises(ReceitaEtapaInvalida, match='estornada'):
            registrar(ids)
        db.session.rollback()
        with pytest.raises(ReceitaEtapaInvalida, match='estornada'):
            estornar_etapa(os_id=ids['os'], etapa_id=eid, usuario='revisor', motivo='Repetição')
        db.session.rollback()
        assert ReconhecimentoReceitaOS.query.count() == 2
        assert snapshot(ids) == antes


@pytest.mark.parametrize('kw',[
    {'valor':'0'}, {'valor':'-1'}, {'valor':'0.001'}, {'valor':'NaN'}, {'valor':'Infinity'},
    {'valor':'10000000000'}, {'usuario':''}, {'usuario':None}, {'usuario':'x'*101},
    {'descricao':' '}, {'descricao':'x'*256}, {'chave':''}, {'chave':'x'*65},
    {'competencia':date(2026,9,14)}, {'competencia':date.today()+timedelta(days=1)},
    {'competencia':datetime(2026,9,17)}, {'os_id':9999999},
])
def test_rejeita_entrada_invalida(caso_jumirim_ficticio,kw):
    app,ids = caso_jumirim_ficticio
    with app.app_context():
        with pytest.raises(ReceitaEtapaInvalida): registrar(ids,**kw)
        db.session.rollback()
        assert ReconhecimentoReceitaOS.query.count() == 0


@pytest.mark.parametrize('mudanca',[{'ativo':False},{'status':'cancelada'},{'tipo_os':'operacional'}])
def test_bloqueia_os_inapta(caso_jumirim_ficticio,mudanca):
    app,ids = caso_jumirim_ficticio
    with app.app_context():
        ordem=db.session.get(OrdemServico,ids['os'])
        for k,v in mudanca.items(): setattr(ordem,k,v)
        db.session.commit()
        with pytest.raises(ReceitaEtapaInvalida): registrar(ids)
        db.session.rollback()
        assert ReconhecimentoReceitaOS.query.count() == 0


def test_duplicidade_e_rollback(caso_jumirim_ficticio):
    app,ids=caso_jumirim_ficticio
    with app.app_context():
        registrar(ids); db.session.commit()
        for kw in ({'chave':'nova'}, {'valor':'1'}, {'usuario':'outro'}):
            with pytest.raises(ReceitaEtapaInvalida): registrar(ids,**kw)
            db.session.rollback()
        e=registrar(ids,chave='nova',descricao='Etapa B',valor='1'); assert e.id
        db.session.rollback()
        assert ReconhecimentoReceitaOS.query.count() == 1
        e=ReconhecimentoReceitaOS.query.one()
        estornar_etapa(os_id=ids['os'],etapa_id=e.id,usuario='teste',motivo='Revisão')
        db.session.rollback()
        assert ReconhecimentoReceitaOS.query.one().ativo is True


@pytest.mark.parametrize('kw',[{'motivo':''},{'motivo':'x'*1001},{'usuario':''},{'etapa_id':999999}])
def test_estorno_invalido_preserva_etapa(caso_jumirim_ficticio,kw):
    app,ids=caso_jumirim_ficticio
    with app.app_context():
        e=registrar(ids); db.session.commit()
        dados=dict(os_id=ids['os'],etapa_id=e.id,usuario='teste',motivo='Revisão')
        dados.update(kw)
        with pytest.raises(ReceitaEtapaInvalida): estornar_etapa(**dados)
        db.session.rollback()
        assert ReconhecimentoReceitaOS.query.one().ativo is True
