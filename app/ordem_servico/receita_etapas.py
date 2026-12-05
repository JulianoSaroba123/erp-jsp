"""Reconhecimento por etapas. Serviço interno: chamador confirma ou reverte."""
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import func
from app.extensoes import db
from app.ordem_servico.ordem_servico_model import OrdemServico, ReconhecimentoReceitaOS


class ReceitaEtapaInvalida(ValueError):
    pass


def _texto(valor, campo, limite):
    if not isinstance(valor, (str, int)) or isinstance(valor, bool):
        raise ReceitaEtapaInvalida(f'{campo} inválido.')
    texto = str(valor).strip()
    if not texto or len(texto) > limite:
        raise ReceitaEtapaInvalida(f'{campo} obrigatório (até {limite} caracteres).')
    return texto


def _id(valor):
    if isinstance(valor, bool) or not isinstance(valor, int) or valor <= 0:
        raise ReceitaEtapaInvalida('Identificador inválido.')
    return valor


def _valor(valor):
    try:
        n = Decimal(str(valor).strip().replace(',', '.'))
        if not n.is_finite() or not 0 < n <= Decimal('9999999999.99'):
            raise InvalidOperation
        q = n.quantize(Decimal('0.01'))
        if q != n:
            raise InvalidOperation
        return q
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ReceitaEtapaInvalida('Valor de etapa inválido.') from exc


def _lock_os(os_id):
    ordem = (db.session.query(OrdemServico).filter_by(id=_id(os_id))
             .populate_existing().with_for_update().one_or_none())
    if ordem is None:
        raise ReceitaEtapaInvalida('OS inexistente.')
    return ordem


def total_reconhecido_ativo(os_id):
    """Total líquido vigente do contrato; não é uma apuração DRE por competência."""
    total = db.session.query(func.coalesce(func.sum(ReconhecimentoReceitaOS.valor), 0)).filter_by(
        ordem_servico_id=_id(os_id), ativo=True).scalar()
    return Decimal(str(total)).quantize(Decimal('0.01'))


def registrar_etapa(*, os_id, competencia, descricao, valor, usuario, chave):
    """Trava a OS antes de consultar etapas. Não confirma transação nem movimenta caixa."""
    if type(competencia) is not date or competencia > date.today():
        raise ReceitaEtapaInvalida('Competência inválida ou futura.')
    descricao = _texto(descricao, 'Descrição', 255)
    usuario = _texto(usuario, 'Usuário', 100)
    chave = _texto(chave, 'Chave da operação', 64)
    quantia = _valor(valor)
    ordem = _lock_os(os_id)
    if not ordem.ativo or str(ordem.status or '').strip().lower() in {'cancelada', 'cancelado'}:
        raise ReceitaEtapaInvalida('OS inativa ou cancelada.')
    if str(ordem.tipo_os or '').strip().lower() != 'comercial':
        raise ReceitaEtapaInvalida('Reconhecimento permitido somente em OS comercial.')
    if not ordem.data_abertura or competencia < ordem.data_abertura:
        raise ReceitaEtapaInvalida('Competência anterior à abertura da OS.')
    existente = (ReconhecimentoReceitaOS.query.filter_by(chave_operacao=chave)
                 .populate_existing().one_or_none())
    if existente is not None:
        if not existente.ativo:
            raise ReceitaEtapaInvalida('Chave de operação estornada não pode ser reutilizada.')
        if (existente.ordem_servico_id, existente.data_competencia, existente.descricao,
                existente.valor, existente.usuario) != (os_id, competencia, descricao, quantia, usuario):
            raise ReceitaEtapaInvalida('Chave já registrada com outros dados.')
        return existente
    if ReconhecimentoReceitaOS.query.filter_by(ordem_servico_id=os_id, data_competencia=competencia,
            descricao=descricao, valor=quantia, ativo=True).first() is not None:
        raise ReceitaEtapaInvalida('Etapa idêntica já registrada.')
    if total_reconhecido_ativo(os_id) + quantia > Decimal(str(ordem.valor_total or 0)):
        raise ReceitaEtapaInvalida('Reconhecimento ultrapassa o valor total da OS.')
    etapa = ReconhecimentoReceitaOS(ordem_servico_id=os_id, data_competencia=competencia,
        descricao=descricao, valor=quantia, usuario=usuario, chave_operacao=chave)
    db.session.add(etapa)
    db.session.flush()
    return etapa


def estornar_etapa(*, os_id, etapa_id, usuario, motivo):
    """Preserva a etapa original e grava quem, quando e por quê; sem commit interno."""
    usuario = _texto(usuario, 'Usuário', 100)
    motivo = _texto(motivo, 'Motivo do estorno', 1000)
    _id(etapa_id)
    # A correção de um reconhecimento anterior deve ser possível mesmo se a OS
    # foi cancelada/inativada. A autorização do operador é responsabilidade da rota.
    _lock_os(os_id)
    etapa = (ReconhecimentoReceitaOS.query.filter_by(id=etapa_id, ordem_servico_id=os_id)
             .populate_existing().with_for_update().one_or_none())
    if etapa is None or not etapa.ativo:
        raise ReceitaEtapaInvalida('Etapa inexistente, incompatível ou já estornada.')
    from app.ordem_servico.receita_protecao_contratual import _autorizar_estorno
    with _autorizar_estorno(db.session(), etapa):
        etapa.ativo = False
        etapa.usuario_estorno = usuario
        etapa.motivo_estorno = motivo
        etapa.data_estorno = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.flush()
    return etapa
