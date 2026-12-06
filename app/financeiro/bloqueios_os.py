"""Bloqueio dos vínculos de OS antes dos títulos financeiros.

Usar antes de modificar títulos. O chamador controla commit/rollback.
Não constitui uma ordem global para todos os fluxos legados ou lotes.
"""
from app.financeiro.conciliacao_service import ConciliacaoInvalida
from app.financeiro.financeiro_model import LancamentoFinanceiro


def bloquear_lancamentos_com_os(session, ids_lancamentos):
    """OS (ID), parcelas (ID), títulos (ID); revalidar vínculos após lock.

    As primeiras leituras usam colunas, não instâncias ORM antigas. Se outro
    escritor mudou um vínculo durante a aquisição dos locks, abortar em vez
    de adquirir uma nova OS fora da sequência ordenada.
    """
    ids = sorted(set(ids_lancamentos))
    if not ids:
        return []
    with session.no_autoflush:
        antes = {
            id_: (os_id, parcela_id)
            for id_, os_id, parcela_id in session.query(
                LancamentoFinanceiro.id,
                LancamentoFinanceiro.ordem_servico_id,
                LancamentoFinanceiro.ordem_servico_parcela_id,
            ).filter(LancamentoFinanceiro.id.in_(ids)).order_by(
                LancamentoFinanceiro.id).all()
        }
        ids_os = sorted({os_id for os_id, _ in antes.values() if os_id is not None})
        if ids_os:
            from app.ordem_servico.ordem_servico_model import OrdemServico, OrdemServicoParcela
            ordens = session.query(OrdemServico.id).filter(
                OrdemServico.id.in_(ids_os)).order_by(
                OrdemServico.id).with_for_update().all()
            if {r[0] for r in ordens} != set(ids_os):
                raise ConciliacaoInvalida("Vínculo de OS inexistente; revisão necessária.")
            # Todas as parcelas, inclusive históricas, pois a baixa sem parcelas
            # também precisa verificar a ausência de histórico.
            parcelas = dict(session.query(
                OrdemServicoParcela.id, OrdemServicoParcela.ordem_servico_id,
            ).filter(OrdemServicoParcela.ordem_servico_id.in_(ids_os)).order_by(
                OrdemServicoParcela.id).with_for_update().all())
        else:
            parcelas = {}
        for os_id, parcela_id in antes.values():
            if parcela_id is not None and (
                os_id is None or parcelas.get(parcela_id) != os_id
            ):
                raise ConciliacaoInvalida("Vínculo de parcela/OS divergente; revisão necessária.")

        titulos = session.query(LancamentoFinanceiro).filter(
            LancamentoFinanceiro.id.in_(ids)).order_by(
            LancamentoFinanceiro.id).populate_existing().with_for_update().all()
        depois = {t.id: (t.ordem_servico_id, t.ordem_servico_parcela_id) for t in titulos}
        if antes != depois:
            raise ConciliacaoInvalida("Vínculos financeiros mudaram durante a operação; tente novamente.")
        return titulos
