"""Fundacao ORM: nao representa autorizacao de reconhecimento de receita."""
from datetime import date
from decimal import Decimal
import pytest
from sqlalchemy.exc import IntegrityError
from app.extensoes import db
from app.ordem_servico.ordem_servico_model import OrdemServico, ReconhecimentoReceitaOS
from app.financeiro.financeiro_model import ContaBancaria, LancamentoFinanceiro, ExtratoBancario
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio


def etapa(os_id, chave='sf-model-1', valor='123.45'):
    return ReconhecimentoReceitaOS(ordem_servico_id=os_id, data_competencia=date(2026,9,17),
        descricao='Etapa ficticia', valor=Decimal(valor), usuario='teste', chave_operacao=chave)


def test_orm_etapa_independente_do_financeiro(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        def estado():
            conta = db.session.get(ContaBancaria, ids['conta'])
            extrato = db.session.get(ExtratoBancario, ids['extrato'])
            ordem = db.session.get(OrdemServico, ids['os'])
            return (conta.saldo_atual, extrato.conciliado, extrato.valor,
                    LancamentoFinanceiro.query.count(), ordem.status_pagamento,
                    tuple(sorted((p.id,p.pago,p.data_pagamento) for p in ordem.parcelas)))
        antes = estado()
        assert ReconhecimentoReceitaOS.query.count() == 0
        e = etapa(ids['os']); db.session.add(e); db.session.commit()
        eid = e.id; db.session.expire_all()
        e = db.session.get(ReconhecimentoReceitaOS, eid)
        assert e.valor == Decimal('123.45') and e.ativo is True
        assert e.criado_em and e.atualizado_em
        assert e.ordem_servico.id == ids['os']
        assert e in e.ordem_servico.etapas_receita
        assert estado() == antes


@pytest.mark.parametrize('valor,chave',[('0','zero'),('-1','negativo'),('1','sf-model-1')])
def test_orm_restricoes(caso_jumirim_ficticio, valor, chave):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        db.session.add(etapa(ids['os'])); db.session.commit()
        db.session.add(etapa(ids['os'], chave, valor))
        with pytest.raises(IntegrityError):
            db.session.flush()
        db.session.rollback()
        assert ReconhecimentoReceitaOS.query.count() == 1
