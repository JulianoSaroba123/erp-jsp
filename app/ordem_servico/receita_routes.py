"""Interface de reconhecimento por etapas, desabilitada por padrão."""
from datetime import date
from decimal import Decimal
import hmac
import secrets
from functools import wraps

from flask import abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from app.extensoes import db
from app.ordem_servico.ordem_servico_model import OrdemServico, ReconhecimentoReceitaOS
from app.ordem_servico.receita_etapas import registrar_etapa, estornar_etapa, total_reconhecido_ativo, ReceitaEtapaInvalida
from app.ordem_servico.receita_protecao_contratual import ContratoReceitaInvalido

CSRF = '_csrf_sf_receita_etapas'


def _acesso(fn):
    @wraps(fn)
    @login_required
    def wrapper(*args, **kwargs):
        if current_app.config.get('SMART_FINANCE_RECEITA_UI') is not True:
            abort(404)
        if getattr(current_user, 'tipo_usuario', None) != 'admin':
            abort(403)
        return fn(*args, **kwargs)
    return wrapper


def _confirmar():
    esperado = session.get(CSRF)
    recebido = request.form.get('csrf_receita', '')
    if not isinstance(esperado, str) or not esperado or not hmac.compare_digest(esperado.encode('utf-8'), recebido.encode('utf-8')):
        abort(400)
    if request.form.get('confirmar') != 'sim':
        abort(400, description='Confirmação explícita obrigatória.')


def _operar(id, fn):
    _confirmar()
    destino = url_for('ordem_servico.receita_etapas_os', id=id)
    try:
        fn()
        db.session.commit()
        flash('Reconhecimento atualizado com histórico. Caixa e parcelas não foram alterados.', 'success')
    except (ReceitaEtapaInvalida, ContratoReceitaInvalido, ValueError) as exc:
        db.session.rollback()
        flash(str(exc), 'warning')
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Falha ao atualizar reconhecimento da OS %s', id)
        flash('Não foi possível confirmar a operação. Revise antes de tentar novamente.', 'danger')
    return redirect(destino, code=303)


def registrar_rotas_receita(bp):
    @bp.route('/<int:id>/receita-etapas', methods=['GET', 'POST'])
    @_acesso
    def receita_etapas_os(id):
        ordem = db.get_or_404(OrdemServico, id)
        if request.method == 'POST':
            def registrar():
                try:
                    competencia = date.fromisoformat(request.form.get('competencia', ''))
                except ValueError as exc:
                    raise ReceitaEtapaInvalida('Informe uma data de competência válida.') from exc
                registrar_etapa(os_id=id, competencia=competencia,
                    descricao=request.form.get('descricao'), valor=request.form.get('valor'),
                    usuario=current_user.id, chave=request.form.get('chave_operacao'))
            return _operar(id, registrar)
        csrf = session.setdefault(CSRF, secrets.token_urlsafe(32))
        etapas = ReconhecimentoReceitaOS.query.filter_by(ordem_servico_id=id).order_by(
            ReconhecimentoReceitaOS.data_competencia.desc(), ReconhecimentoReceitaOS.id.desc()).all()
        contratado = Decimal(str(ordem.valor_total or 0))
        reconhecido = total_reconhecido_ativo(id)
        pode_registrar = bool(ordem.ativo and ordem.tipo_os == 'comercial' and
            str(ordem.status or '').strip().lower() not in {'cancelada', 'cancelado'} and contratado > reconhecido)
        return render_template('os/receita_etapas.html', ordem=ordem, etapas=etapas,
            contratado=contratado, reconhecido=reconhecido, disponivel=contratado-reconhecido,
            pode_registrar=pode_registrar, csrf=csrf, chave=secrets.token_urlsafe(32), hoje=date.today())

    @bp.route('/<int:id>/receita-etapas/<int:etapa_id>/estornar', methods=['POST'])
    @_acesso
    def estornar_receita_etapa(id, etapa_id):
        db.get_or_404(OrdemServico, id)
        return _operar(id, lambda: estornar_etapa(os_id=id, etapa_id=etapa_id,
            usuario=current_user.id, motivo=request.form.get('motivo')))
