"""E.14: proteção contratual no ciclo transacional ORM.

A validação final ocorre antes do commit externo, após os flushes. Locks
na OS antecedem os flushes de alterações relevantes. SQL direto e operações
bulk não fazem parte desta proteção ORM; não liberar antes de homologá-los.
"""
from contextlib import contextmanager
from decimal import Decimal

from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session

from app.ordem_servico.ordem_servico_model import (
    OrdemServico, OrdemServicoItem, OrdemServicoProduto, ReconhecimentoReceitaOS,
)


class ContratoReceitaInvalido(ValueError):
    """Operação rejeitada; o chamador deve executar rollback."""


_CHAVE = 'jsp_sf_contratos_alterados_v1'
_CHAVE_ESTORNO = 'jsp_sf_estorno_autorizado_v1'
_ORIGINAIS = ('id', 'ordem_servico_id', 'data_competencia', 'descricao', 'valor',
              'usuario', 'chave_operacao', 'criado_em', 'atualizado_em')
_ESTORNO = ('ativo', 'usuario_estorno', 'motivo_estorno', 'data_estorno')
_FILHOS = (OrdemServicoItem, OrdemServicoProduto)
_OS = OrdemServico.__table__
_ETAPA = ReconhecimentoReceitaOS.__table__


def _ids_filho(conn, obj):
    estado = inspect(obj)
    ids = {obj.ordem_servico_id}
    # Relationship assignment pode ainda não ter sincronizado o FK no flush.
    for ordem in estado.attrs.ordem_servico.history.added:
        if ordem is not None:
            ids.add(ordem.id)
    if estado.identity:
        tabela = obj.__table__
        ids.add(conn.execute(select(tabela.c.ordem_servico_id).where(
            tabela.c.id == estado.identity[0])).scalar_one_or_none())
    return {i for i in ids if i is not None}


def _travar(conn, ids):
    if ids:
        conn.execute(select(_OS.c.id).where(_OS.c.id.in_(sorted(ids)))
                     .order_by(_OS.c.id).with_for_update()).all()


@contextmanager
def _autorizar_estorno(session, etapa):
    """Escopo interno de um único flush do serviço; não substitui permissão da rota."""
    if _CHAVE_ESTORNO in session.info:
        raise ContratoReceitaInvalido('Já existe um estorno em execução nesta sessão.')
    session.info[_CHAVE_ESTORNO] = etapa
    try:
        yield
    finally:
        session.info.pop(_CHAVE_ESTORNO, None)


def _validar_etapa_persistida(session, conn, etapa):
    estado = inspect(etapa)
    original = conn.execute(select(_ETAPA).where(
        _ETAPA.c.id == estado.identity[0])).mappings().one_or_none()
    if original is None:
        raise ContratoReceitaInvalido('Etapa persistida não encontrada.')
    rel = estado.attrs.ordem_servico.history
    if rel.has_changes() and (not rel.added or any(
            o is None or o.id != original['ordem_servico_id'] for o in rel.added)):
        raise ContratoReceitaInvalido('Vínculo da etapa reconhecida é imutável.')
    if any(estado.attrs[c].history.has_changes() and getattr(etapa, c) != original[c]
           for c in _ORIGINAIS):
        raise ContratoReceitaInvalido('Dados originais do reconhecimento são imutáveis.')
    if not any(estado.attrs[c].history.has_changes() and getattr(etapa, c) != original[c]
               for c in _ESTORNO):
        return
    if (session.info.get(_CHAVE_ESTORNO) is not etapa or not original['ativo']
            or etapa.ativo is not False
            or any(original[c] is not None for c in _ESTORNO[1:])
            or not etapa.usuario_estorno or not etapa.motivo_estorno or not etapa.data_estorno):
        raise ContratoReceitaInvalido('Estorno somente pelo serviço; histórico não pode ser alterado ou reativado.')


@event.listens_for(Session, 'before_flush')
def _registrar_alteracoes(session, flush_context, instances):
    objetos = set(session.new) | set(session.dirty) | set(session.deleted)
    relevantes = [obj for obj in objetos if isinstance(obj, (OrdemServico, *_FILHOS, ReconhecimentoReceitaOS))]
    if not relevantes:
        return
    conn = session.connection()
    ids = set()
    excluidas = set()
    etapas_persistidas = []
    for obj in relevantes:
        if isinstance(obj, OrdemServico):
            if obj.id is not None:
                ids.add(obj.id)
                if obj in session.deleted:
                    excluidas.add(obj.id)
        elif isinstance(obj, _FILHOS):
            ids.update(_ids_filho(conn, obj))
        elif obj in session.deleted:
            raise ContratoReceitaInvalido('Histórico de reconhecimento não pode ser excluído.')
        else:
            ids.update(_ids_filho(conn, obj))
            if obj not in session.new:
                etapas_persistidas.append(obj)
    _travar(conn, ids)
    for etapa in etapas_persistidas:
        _validar_etapa_persistida(session, conn, etapa)
    if excluidas and conn.execute(select(_ETAPA.c.id).where(
            _ETAPA.c.ordem_servico_id.in_(sorted(excluidas))).limit(1)).first():
        raise ContratoReceitaInvalido('OS com histórico de reconhecimento não pode ser excluída.')
    if ids:
        session.info.setdefault(_CHAVE, set()).update(ids)


def _decimal(valor):
    return Decimal(str(valor if valor is not None else 0))


def _validar_final(conn, ids):
    _travar(conn, ids)
    totais = conn.execute(select(_ETAPA.c.ordem_servico_id,
        func.sum(_ETAPA.c.valor).label('reconhecido'))
        .where(_ETAPA.c.ordem_servico_id.in_(sorted(ids)), _ETAPA.c.ativo.is_(True))
        .group_by(_ETAPA.c.ordem_servico_id)).all()
    for os_id, reconhecido in totais:
        ordem = conn.execute(select(_OS.c.ativo, _OS.c.status, _OS.c.tipo_os,
            _OS.c.valor_total, _OS.c.valor_desconto).where(_OS.c.id == os_id)).mappings().one_or_none()
        if ordem is None or not ordem['ativo'] or str(ordem['status'] or '').strip().lower() in {'cancelada', 'cancelado'}:
            raise ContratoReceitaInvalido('OS com receita reconhecida não pode ser cancelada ou inativada.')
        if str(ordem['tipo_os'] or '').strip().lower() != 'comercial':
            raise ContratoReceitaInvalido('OS com receita reconhecida deve permanecer comercial.')
        # Verifica também os itens efetivamente ativos, mesmo que o cabeçalho
        # não tenha sido recalculado por uma edição direta de um item.
        calculado = -_decimal(ordem['valor_desconto'])
        for classe in _FILHOS:
            t = classe.__table__
            calculado += _decimal(conn.execute(select(func.coalesce(func.sum(t.c.valor_total), 0))
                .where(t.c.ordem_servico_id == os_id, t.c.ativo.is_(True))).scalar_one())
        if min(_decimal(ordem['valor_total']), calculado) < _decimal(reconhecido):
            raise ContratoReceitaInvalido('Valor contratual da OS não pode ficar abaixo da receita reconhecida.')


@event.listens_for(Session, 'before_commit')
def _validar_commit(session):
    # Savepoints intermediários não são a conclusão da transação externa.
    if session.in_nested_transaction():
        return
    if not session.info.get(_CHAVE) and not any(isinstance(o, (OrdemServico, *_FILHOS, ReconhecimentoReceitaOS))
            for o in set(session.new) | set(session.dirty) | set(session.deleted)):
        return
    session.flush()
    ids = session.info.get(_CHAVE)
    if ids:
        _validar_final(session.connection(), ids)


@event.listens_for(Session, 'after_transaction_end')
def _limpar_transacao(session, transaction):
    if transaction.parent is None:
        session.info.pop(_CHAVE, None)
