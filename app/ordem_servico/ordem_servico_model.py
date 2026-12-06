# -*- coding: utf-8 -*-
"""
ERP JSP v3.0 - Model de Ordem de Serviço
========================================

Model para gerenciamento de ordens de serviço.
Controla abertura, execução e fechamento de serviços.

Autor: JSP Soluções
Data: 2025
"""

from app.extensoes import db
from app.models import BaseModel
from decimal import Decimal
from datetime import datetime, date
from sqlalchemy import func, event

# Constantes para padronização
STATUS_CHOICES = [
    ('pendente', 'Pendente'),
    ('em_execucao', 'Em Execução'),
    ('concluida', 'Concluída'),
    ('cancelada', 'Cancelada')
]

PRIORIDADE_CHOICES = [
    ('baixa', 'Baixa'),
    ('normal', 'Normal'),
    ('alta', 'Alta'),
    ('urgente', 'Urgente')
]

TIPO_OS_CHOICES = [
    ('comercial', 'Comercial - Com valores financeiros'),
    ('operacional', 'Operacional - Apenas controle interno')
]

# Dicionários para mapeamento
STATUS_MAP = dict(STATUS_CHOICES)
PRIORIDADE_MAP = dict(PRIORIDADE_CHOICES)
TIPO_OS_MAP = dict(TIPO_OS_CHOICES)


class OrdemServico(BaseModel):
    """
    Model para Ordem de Serviço.
    
    Controla todo o ciclo de vida das ordens de serviço,
    desde a abertura até o fechamento.
    """
    
    __tablename__ = 'ordem_servico'
    
    @property
    def apontamentos_revisao(self):
        """Versão do conjunto para detectar formulários antigos antes da edição."""
        import hashlib
        dados = '|'.join(f'{t.id}:{t.atualizado_em}:{t.ativo}' for t in sorted(self.colaboradores_trabalho, key=lambda x: x.id or 0))
        return hashlib.sha256(dados.encode()).hexdigest()

    # Constantes da classe
    STATUS_CHOICES = STATUS_CHOICES
    PRIORIDADE_CHOICES = PRIORIDADE_CHOICES
    TIPO_OS_CHOICES = TIPO_OS_CHOICES
    STATUS_MAP = STATUS_MAP
    PRIORIDADE_MAP = PRIORIDADE_MAP
    TIPO_OS_MAP = TIPO_OS_MAP
    
    # Campos básicos
    numero = db.Column(db.String(20), unique=True, nullable=False, index=True)
    
    # Preferência de relatório: incluir imagens anexadas no PDF
    incluir_imagens_relatorio = db.Column(db.Boolean, default=False)
    
    # Relacionamento com proposta (opcional)
    proposta_id = db.Column(db.Integer, db.ForeignKey('propostas.id'), nullable=True)
    proposta = db.relationship('Proposta', backref='ordens_servico')
    
    # Cliente
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False)
    cliente = db.relationship('Cliente', backref='ordens_servico')
    
    # Solicitação
    solicitante = db.Column(db.String(200))  # Nome da pessoa que solicitou o serviço
    descricao_problema = db.Column(db.Text)  # Descrição do problema ou defeito
    
    # Dados do serviço
    titulo = db.Column(db.String(200), nullable=False)
    descricao = db.Column(db.Text)
    observacoes = db.Column(db.Text)
    tipo_servico = db.Column(db.String(100))  # Tipo/categoria do serviço
    
    # Tipo de OS (NOVO - v3.1)
    tipo_os = db.Column(db.String(20), default='comercial', nullable=False, server_default='comercial')
    # Possíveis tipos: comercial (com valores), operacional (sem valores)
    
    # Status do serviço (PADRONIZADO)
    status = db.Column(db.String(20), default='pendente', nullable=False, server_default='pendente')
    # Possíveis status: pendente, em_execucao, concluida, cancelada
    
    prioridade = db.Column(db.String(20), default='normal', nullable=False, server_default='normal')
    # Possíveis prioridades: baixa, normal, alta, urgente

        
    # ========================================================
    # CONTROLE FISCAL
    # ========================================================
    # Independente do status operacional e financeiro da OS.
    situacao_fiscal = db.Column(
        db.String(30),
        default='PENDENTE',
        nullable=False,
        server_default='PENDENTE',
        index=True
    )

    motivo_nao_emissao = db.Column(
        db.Text,
        nullable=True
    )

    observacao_fiscal = db.Column(
        db.Text,
        nullable=True
    )

    decisao_fiscal_em = db.Column(
        db.DateTime,
        nullable=True
    )

    decisao_fiscal_usuario_id = db.Column(
        db.Integer,
        db.ForeignKey('usuarios.id', ondelete='SET NULL'),
        nullable=True
    )

    decisao_fiscal_usuario = db.relationship(
        'Usuario',
        foreign_keys=[decisao_fiscal_usuario_id]
    )

    # Datas
    data_abertura = db.Column(db.Date, default=date.today, nullable=False)
    data_prevista = db.Column(db.Date)
    data_inicio = db.Column(db.DateTime)
    data_conclusao = db.Column(db.DateTime)
    
    # Responsável
    tecnico_responsavel = db.Column(db.String(100))
    
    # Valores
    valor_servico = db.Column(db.Numeric(10, 2), default=0.00)
    valor_pecas = db.Column(db.Numeric(10, 2), default=0.00)
    valor_desconto = db.Column(db.Numeric(10, 2), default=0.00)
    valor_total = db.Column(db.Numeric(10, 2), default=0.00)
    
    # Garantia
    prazo_garantia = db.Column(db.Integer, default=0)  # em dias
    
    # Controles
    equipamento = db.Column(db.String(200))
    marca_modelo = db.Column(db.String(200))
    numero_serie = db.Column(db.String(100))
    defeito_relatado = db.Column(db.Text)
    diagnostico = db.Column(db.Text)
    diagnostico_tecnico = db.Column(db.Text)
    solucao = db.Column(db.Text)
    
    # Controle de KM
    km_inicial = db.Column(db.Integer)
    km_final = db.Column(db.Integer)
    total_km = db.Column(db.String(20))  # Formato: "15.5 km"
    
    # Controle de Tempo
    hora_inicial = db.Column(db.Time)
    hora_final = db.Column(db.Time)
    intervalo_almoco = db.Column(db.Integer, default=60)  # Intervalo de almoço em minutos
    total_horas = db.Column(db.String(20))  # Formato: "2h 30min"
    
    # Controle de Tempo Detalhado (Sistema de 6 campos)
    hora_entrada_manha = db.Column(db.Time)  # Entrada pela manhã
    hora_saida_almoco = db.Column(db.Time)   # Saída para almoço
    hora_retorno_almoco = db.Column(db.Time) # Retorno do almoço
    hora_saida = db.Column(db.Time)          # Saída no final do período
    hora_entrada_extra = db.Column(db.Time)  # Entrada para horas extras (opcional)
    hora_saida_extra = db.Column(db.Time)    # Saída após horas extras (opcional)
    horas_normais = db.Column(db.Numeric(10, 2))  # Horas normais em formato decimal
    horas_extras = db.Column(db.Numeric(10, 2))  # Horas extras em formato decimal
    
    # Condições de Pagamento
    condicao_pagamento = db.Column(db.String(50), default='a_vista')  # a_vista, parcelado
    numero_parcelas = db.Column(db.Integer, default=1)
    valor_entrada = db.Column(db.Numeric(10, 2), default=0.00)  # Valor da entrada
    data_primeira_parcela = db.Column(db.Date)  # Data da primeira parcela
    data_vencimento_pagamento = db.Column(db.Date)  # Data de vencimento do pagamento (para à vista)
    descricao_pagamento = db.Column(db.Text)  # Descrição detalhada das condições
    status_pagamento = db.Column(db.String(20), default='pendente')  # pendente, parcial, pago, vencido
    
    # Anexos e Documentos
    observacoes_anexos = db.Column(db.Text)  # Observações sobre anexos
    
    # Assinaturas Digitais
    assinatura_cliente = db.Column(db.Text)  # Assinatura do cliente em base64
    assinatura_cliente_nome = db.Column(db.String(200))  # Nome de quem assinou (cliente)
    assinatura_cliente_data = db.Column(db.DateTime)  # Data/hora da assinatura do cliente
    assinatura_tecnico = db.Column(db.Text)  # Assinatura do técnico em base64
    assinatura_tecnico_nome = db.Column(db.String(200))  # Nome do técnico que assinou
    assinatura_tecnico_data = db.Column(db.DateTime)  # Data/hora da assinatura do técnico
    
    # Meta campos herdados de BaseModel:
    # id, data_criacao, data_atualizacao, ativo, usuario_criacao, usuario_atualizacao
    
    def __repr__(self):
        return f'<OrdemServico {self.numero}: {self.titulo}>'
    
    def __str__(self):
        return f'OS {self.numero} - {self.titulo}'
    
    @property
    def status_formatado(self):
        """Retorna status formatado para exibição."""
        return STATUS_MAP.get(self.status, self.status.title())
    
    @property
    def prioridade_formatada(self):
        """Retorna prioridade formatada para exibição."""
        return PRIORIDADE_MAP.get(self.prioridade, self.prioridade.title())
    
    @property
    def tipo_os_formatado(self):
        """Retorna tipo de OS formatado para exibição."""
        return TIPO_OS_MAP.get(self.tipo_os, self.tipo_os.title())
    
    @property
    def eh_operacional(self):
        """Verifica se a OS é do tipo operacional (sem valores)."""
        return self.tipo_os == 'operacional'
    
    @property
    def eh_comercial(self):
        """Verifica se a OS é do tipo comercial (com valores)."""
        return self.tipo_os == 'comercial'

    @property
    def modo_operacional(self):
        """Retorna o modo operacional padronizado da OS."""
        if self.tipo_os != 'operacional':
            return 'atendimento'
        return 'diaria' if (self.tipo_servico or '').lower() == 'diaria' else 'atendimento'

    @property
    def eh_diaria(self):
        """Indica se a OS operacional está em modo diária."""
        return self.modo_operacional == 'diaria'

    @property
    def eh_atendimento(self):
        """Indica se a OS está em modo atendimento."""
        return self.modo_operacional == 'atendimento'
    
    @property
    def km_total(self):
        """Calcula KM total percorrido."""
        if self.km_inicial and self.km_final and self.km_final > self.km_inicial:
            return self.km_final - self.km_inicial
        return 0
    
    @property
    def tempo_total_decimal(self):
        """Calcula tempo total em decimal (horas)."""
        if self.hora_inicial and self.hora_final:
            from datetime import datetime, timedelta
            
            # Converte time para datetime para cálculo
            hoje = datetime.today().date()
            inicio = datetime.combine(hoje, self.hora_inicial)
            fim = datetime.combine(hoje, self.hora_final)
            
            # Se hora final for menor, assume que passou para o dia seguinte
            if fim < inicio:
                fim += timedelta(days=1)
            
            diferenca = fim - inicio
            return diferenca.total_seconds() / 3600  # converte para horas
        return 0
    
    @property
    def data_vencimento_efetiva(self):
        """
        Retorna a data de vencimento efetiva baseada na condição de pagamento:
        - Para parcelado: data da primeira parcela
        - Para à vista: data de vencimento do pagamento
        """
        if self.condicao_pagamento == 'parcelado':
            return self.data_primeira_parcela
        else:
            return self.data_vencimento_pagamento
    
    @property
    def dias_para_vencimento(self):
        """Calcula quantos dias faltam para o vencimento."""
        data_venc = self.data_vencimento_efetiva
        if data_venc:
            from datetime import date
            diferenca = data_venc - date.today()
            return diferenca.days
        return None
    
    @property
    def tempo_total_formatado(self):
        """Retorna tempo total formatado (HH:MM)."""
        tempo_decimal = self.tempo_total_decimal
        if tempo_decimal > 0:
            horas = int(tempo_decimal)
            minutos = int((tempo_decimal - horas) * 60)
            return f"{horas:02d}:{minutos:02d}"
        return "00:00"
    
    @property
    def total_horas_colaboradores(self):
        """Calcula total de horas trabalhadas por todos os colaboradores."""
        if not hasattr(self, 'colaboradores_trabalho'):
            return 0.0
        total = sum(float(c.total_horas or 0) for c in self.colaboradores_trabalho if c.ativo)
        return total
    
    @property
    def total_horas_colaboradores_formatado(self):
        """Retorna total de horas dos colaboradores em formato legível."""
        total = self.total_horas_colaboradores
        if total > 0:
            horas_inteiras = int(total)
            minutos = int((total - horas_inteiras) * 60)
            if minutos > 0:
                return f'{horas_inteiras}h {minutos}min'
            else:
                return f'{horas_inteiras}h'
        return '0h'
    
    @property
    def valor_total_servicos(self):
        """Calcula valor total dos serviços."""
        total = sum(item.valor_total for item in self.servicos)
        return Decimal(str(total)) if total else Decimal('0')
    
    @property
    def valor_total_produtos(self):
        """Calcula valor total dos produtos."""
        total = sum(produto.valor_total for produto in self.produtos_utilizados)
        return Decimal(str(total)) if total else Decimal('0')
    
    @property
    def valor_total_calculado_novo(self):
        """Calcula valor total (serviços + produtos - desconto)."""
        servicos = Decimal(str(self.valor_total_servicos or 0))
        produtos = Decimal(str(self.valor_total_produtos or 0))
        desconto = Decimal(str(self.valor_desconto or 0))
        total = servicos + produtos - desconto
        return float(total)
    
    @property
    def status_cor(self):
        """Retorna cor do status para exibição."""
        cores = {
            'pendente': 'warning',
            'em_execucao': 'primary',
            'concluida': 'success',
            'finalizada': 'success',  # legado
            'cancelada': 'danger'
        }
        return cores.get(self.status, 'secondary')
    
    @property
    def prioridade_cor(self):
        """Retorna cor da prioridade para exibição."""
        cores = {
            'baixa': 'success',
            'normal': 'secondary',
            'alta': 'warning',
            'urgente': 'danger'
        }
        return cores.get(self.prioridade, 'secondary')
    
    @property
    def valor_total_calculado(self):
        """Calcula valor total (serviço + peças - desconto)."""
        servico = Decimal(str(self.valor_servico or 0))
        pecas = Decimal(str(self.valor_pecas or 0))
        desconto = Decimal(str(self.valor_desconto or 0))
        return servico + pecas - desconto
    
    @property
    def prazo_vencido(self):
        """Verifica se o prazo está vencido."""
        if not self.data_prevista or self.status in ['finalizada', 'cancelada', 'concluida']:
            return False
        return date.today() > self.data_prevista
    
    @property
    def dias_em_aberto(self):
        """Calcula quantos dias a OS está em aberto."""
        if self.status in ['concluida', 'finalizada', 'cancelada']:
            return 0
        return (date.today() - self.data_abertura).days
    
    @property
    def horas_normais_formatado(self):
        """Retorna horas normais formatadas (ex: '8h 30min')."""
        if not self.horas_normais:
            return '0h'
        try:
            horas_decimal = float(self.horas_normais)
            horas_inteiras = int(horas_decimal)
            minutos = int((horas_decimal - horas_inteiras) * 60)
            return f'{horas_inteiras}h {minutos}min' if minutos > 0 else f'{horas_inteiras}h'
        except (ValueError, TypeError):
            return str(self.horas_normais)
    
    @property
    def horas_extras_formatado(self):
        """Retorna horas extras formatadas (ex: '2h 30min')."""
        if not self.horas_extras:
            return '0h'
        try:
            horas_decimal = float(self.horas_extras)
            horas_inteiras = int(horas_decimal)
            minutos = int((horas_decimal - horas_inteiras) * 60)
            return f'{horas_inteiras}h {minutos}min' if minutos > 0 else f'{horas_inteiras}h'
        except (ValueError, TypeError):
            return str(self.horas_extras)
    
    @classmethod
    def gerar_proximo_numero(cls):
        """
        Gera o próximo número de OS no formato OS2026001, OS2026002, etc.
        
        Sistema inteligente que:
        - Usa o ano atual
        - Busca o maior número existente
        - Garante sequência sem duplicatas
        - Formato: OS + ANO + SEQUENCIAL (4 dígitos)
        """
        from sqlalchemy import text
        
        ano_atual = date.today().year
        prefixo = f"OS{ano_atual}"
        
        try:
            # FIX: Usar SQL puro para evitar erro "Unknown PG numeric type: 1043"
            # Query raw SQL compatível com PostgreSQL e SQLite
            sql = text("""
                SELECT numero 
                FROM ordem_servico 
                WHERE numero LIKE :prefixo AND ativo = true
                ORDER BY numero DESC 
                LIMIT 1
            """)
            
            result = db.session.execute(sql, {"prefixo": f"{prefixo}%"})
            ultima_os = result.first()
            
            maior_numero = 0
            
            if ultima_os:
                try:
                    numero_str = ultima_os[0]  # Pega o primeiro campo do resultado
                    # Extrai apenas a parte numérica (remove "OS2026")
                    parte_numerica = numero_str.replace(prefixo, "")
                    if parte_numerica.isdigit():
                        maior_numero = int(parte_numerica)
                except (ValueError, AttributeError, IndexError):
                    maior_numero = 0
            
            # Próximo número é sempre maior + 1
            proximo_numero = maior_numero + 1
            numero_os = f"{prefixo}{proximo_numero:04d}"
            
            # Verificação de segurança contra duplicatas
            tentativas = 0
            while tentativas < 100:
                check_sql = text("SELECT COUNT(*) FROM ordem_servico WHERE numero = :numero")
                count_result = db.session.execute(check_sql, {"numero": numero_os})
                count = count_result.scalar()
                
                if count == 0:
                    break
                    
                proximo_numero += 1
                numero_os = f"{prefixo}{proximo_numero:04d}"
                tentativas += 1
            
            return numero_os
            
        except Exception as e:
            # Fallback EXTREMO: gera número timestamp-based
            print(f"⚠️ ERRO CRÍTICO ao gerar número de OS: {e}")
            from datetime import datetime
            timestamp = datetime.now().strftime("%H%M%S")
            return f"{prefixo}{timestamp[-4:]}"
    
    @classmethod
    def buscar_por_numero(cls, numero):
        """Busca OS por número."""
        return cls.query.filter_by(numero=numero, ativo=True).first()
    
    @classmethod
    def buscar_por_cliente(cls, cliente_id):
        """Busca OSs de um cliente."""
        return cls.query.filter_by(cliente_id=cliente_id, ativo=True).all()
    
    @classmethod
    def listar_por_status(cls, status):
        """Lista OSs por status."""
        return cls.query.filter_by(status=status, ativo=True).all()
    
    @classmethod
    def estatisticas_dashboard(cls):
        """Retorna estatísticas para o dashboard (PADRONIZADO)."""
        # Total de OS ativas
        total = cls.query.filter_by(ativo=True).count()
        
        # Abertas/Pendentes (aceita ambos: 'pendente' e 'Aberta')
        abertas = cls.query.filter(
            cls.ativo == True,
            db.or_(
                cls.status == 'pendente',
                cls.status == 'Aberta',
                cls.status == 'aberta'
            )
        ).count()
        
        # Em execução/andamento (aceita: 'em_execucao', 'Em Andamento', 'em andamento')
        em_andamento = cls.query.filter(
            cls.ativo == True,
            db.or_(
                cls.status == 'em_execucao',
                cls.status == 'Em Andamento',
                cls.status == 'em_andamento'
            )
        ).count()
        
        # Finalizadas/Concluídas TOTAL (não apenas do mês)
        concluidas_total = cls.query.filter(
            cls.ativo == True,
            db.or_(
                cls.status == 'finalizada',
                cls.status == 'Concluída',
                cls.status == 'concluida'
            )
        ).count()
        
        # Concluídas este mês (para referência adicional)
        from datetime import date
        mes_atual = date.today().month
        ano_atual = date.today().year
        
        concluidas_mes = cls.query.filter(
            cls.ativo == True,
            db.or_(
                cls.status == 'finalizada',
                cls.status == 'Concluída',
                cls.status == 'concluida'
            ),
            db.func.extract('month', cls.data_conclusao) == mes_atual,
            db.func.extract('year', cls.data_conclusao) == ano_atual
        ).count()
        
        print(f"📊 DEBUG Estatísticas:")
        print(f"   Total ativo=True: {total}")
        print(f"   Abertas (pendente/Aberta/aberta): {abertas}")
        print(f"   Em andamento (em_execucao/Em Andamento): {em_andamento}")
        print(f"   Concluídas TOTAL (finalizada/Concluída): {concluidas_total}")
        print(f"   Concluídas no mês {mes_atual}/{ano_atual}: {concluidas_mes}")
        
        return {
            'total': total,
            'abertas': abertas,
            'em_andamento': em_andamento,
            'concluidas_mes': concluidas_total,  # Alterado para mostrar TOTAL ao invés de apenas do mês
            'concluidas_total': concluidas_total  # Novo campo
        }
    
    def iniciar_servico(self):
        """Marca o início do serviço."""
        if self.status in ['pendente', 'aberta']:
            self.status = 'em_execucao'
            self.data_inicio = datetime.now()
            self.save()
    
    def concluir_servico(self):
        """Marca a conclusão do serviço e gera lançamento financeiro."""
        if self.status in ['pendente', 'em_execucao']:
            self.status = 'concluida'
            self.data_conclusao = datetime.now()
            self.save()
            
            # Gerar lançamento financeiro automaticamente
            self.gerar_lancamento_financeiro()
    
    def gerar_lancamento_financeiro(self):
        """
        Gera um lançamento financeiro (conta a receber) quando a OS é finalizada.
        
        Returns:
            LancamentoFinanceiro: Novo lançamento criado ou None se não foi possível
        """
        if self.status not in ['concluida', 'finalizada']:
            return None

        from app.financeiro.financeiro_utils import gerar_lancamento_ordem_servico

        resultado = gerar_lancamento_ordem_servico(self)
        if isinstance(resultado, list):
            return resultado[0] if resultado else None
        return resultado
    
    def cancelar_servico(self):
        """Cancela o serviço."""
        if self.status not in ['concluida', 'finalizada']:
            self.status = 'cancelada'
            self.save()
    
    def calcular_total(self):
        """Calcula e atualiza o valor total."""
        self.valor_total = self.valor_total_calculado
        self.save()

    def validar_dados(self):
        """Valida os dados da ordem de serviço."""
        erros = []
        
        if not self.cliente_id:
            erros.append("Cliente é obrigatório")
        
        if not self.titulo or not self.titulo.strip():
            erros.append("Título é obrigatório")
        
        if self.valor_total is not None and self.valor_total < 0:
            erros.append("Valor total não pode ser negativo")
        
        if self.prazo_garantia is not None and self.prazo_garantia < 0:
            erros.append("Prazo de garantia não pode ser negativo")
        
        return erros
    
    def pode_editar(self):
        """Verifica se a OS pode ser editada."""
        return self.status not in ['concluida', 'finalizada', 'cancelada']
    
    def pode_iniciar(self):
        """Verifica se a OS pode ser iniciada."""
        return self.status in ['pendente', 'aberta']
    
    def pode_concluir(self):
        """Verifica se a OS pode ser concluída."""
        return self.status in ['pendente', 'em_execucao']
    
    def pode_cancelar(self):
        """Verifica se a OS pode ser cancelada."""
        return self.status not in ['concluida', 'finalizada', 'cancelada']
    
    def atualizar_valores_automaticos(self):
        """Atualiza valores automáticos baseados nos itens."""
        # Calcular valor dos serviços
        total_servicos = sum(Decimal(str(item.valor_total or 0)) for item in self.servicos)
        self.valor_servico = total_servicos
        
        # Calcular valor dos produtos
        total_produtos = sum(Decimal(str(produto.valor_total or 0)) for produto in self.produtos_utilizados)
        self.valor_pecas = total_produtos
        
        # Calcular valor total
        desconto = Decimal(str(self.valor_desconto or 0))
        self.valor_total = total_servicos + total_produtos - desconto
        
        return self

    def delete(self):
        """
        Remove a ordem de serviço e todos os registros relacionados.
        
        Deleta primeiro os registros filhos para evitar violação de integridade:
        - Itens de serviço (ordem_servico_itens)
        - Produtos utilizados (ordem_servico_produtos) 
        - Parcelas de pagamento (ordem_servico_parcelas)
        - Anexos (ordem_servico_anexos)
        
        Returns:
            bool: True se removido com sucesso
        """
        try:
            # Importar as classes aqui para evitar import circular
            from app.extensoes import db
            
            # 1. Deletar itens de serviço
            for item in self.servicos:
                db.session.delete(item)
            
            # 2. Deletar produtos utilizados 
            for produto in self.produtos_utilizados:
                db.session.delete(produto)
            
            # 3. Deletar parcelas de pagamento
            for parcela in self.parcelas:
                db.session.delete(parcela)
            
            # 4. Deletar anexos
            for anexo in self.anexos:
                db.session.delete(anexo)
            
            # 5. Finalmente deletar a ordem de serviço
            db.session.delete(self)
            db.session.commit()
            
            return True
            
        except Exception as e:
            db.session.rollback()
            print(f"Erro ao deletar ordem de serviço: {e}")
            raise e


class OrdemServicoFiscalHistorico(db.Model):
    """Registro de auditoria das decisoes fiscais tomadas em uma OS."""

    __tablename__ = 'os_fiscal_historico'

    id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True
    )

    ordem_servico_id = db.Column(
        db.Integer,
        db.ForeignKey('ordem_servico.id', ondelete='CASCADE'),
        nullable=False,
        index=True
    )

    situacao_anterior = db.Column(
        db.String(30),
        nullable=True
    )

    situacao_nova = db.Column(
        db.String(30),
        nullable=False
    )

    motivo = db.Column(
        db.Text,
        nullable=True
    )

    observacao = db.Column(
        db.Text,
        nullable=True
    )

    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey('usuarios.id', ondelete='SET NULL'),
        nullable=True
    )

    criado_em = db.Column(
        db.DateTime,
        default=datetime.utcnow,
        nullable=False,
        index=True
    )

    ordem_servico = db.relationship(
        'OrdemServico',
        backref=db.backref(
            'historico_fiscal',
            lazy='dynamic'
        )
    )

    usuario = db.relationship(
        'Usuario',
        foreign_keys=[usuario_id]
    )

    def __repr__(self):
        return (
            f'<OrdemServicoFiscalHistorico '
            f'os={self.ordem_servico_id} '
            f'{self.situacao_anterior}->{self.situacao_nova}>'
        )


class OrdemServicoItem(BaseModel):
    """
    Model para itens de serviço da ordem.
    
    Representa cada serviço realizado com tipo (hora/dia/fechado),
    quantidade, valor unitário e total.
    """
    
    __tablename__ = 'ordem_servico_itens'
    
    # Relacionamento com ordem de serviço
    ordem_servico_id = db.Column(db.Integer, db.ForeignKey('ordem_servico.id'), nullable=False)
    ordem_servico = db.relationship('OrdemServico', backref='servicos')
    
    # Dados do serviço
    descricao = db.Column(db.String(200), nullable=False)
    tipo_servico = db.Column(db.String(20), default='hora', nullable=False)  # 'hora', 'dia', 'fechado'
    quantidade = db.Column(db.Numeric(5, 2), default=1.00)
    valor_unitario = db.Column(db.Numeric(10, 2), default=0.00)
    valor_total = db.Column(db.Numeric(10, 2), default=0.00)
    
    # Campos antigos mantidos para compatibilidade
    quantidade_dias = db.Column(db.Integer, default=0)
    quantidade_horas = db.Column(db.Numeric(5, 2), default=0.00)
    valor_hora = db.Column(db.Numeric(10, 2), default=0.00)
    
    def __repr__(self):
        return f'<OrdemServicoItem {self.descricao}: {self.quantidade} {self.tipo_servico}>'
    
    def calcular_total(self):
        """Calcula valor total do item (quantidade × valor unitário)."""
        quantidade = Decimal(str(self.quantidade or 0))
        valor_unit = Decimal(str(self.valor_unitario or 0))
        self.valor_total = quantidade * valor_unit
    
    @property
    def tipo_servico_display(self):
        """Retorna descrição amigável do tipo de serviço."""
        tipos = {
            'hora': 'Por Hora',
            'dia': 'Por Dia', 
            'fechado': 'Serviço Fechado'
        }
        return tipos.get(self.tipo_servico, 'Por Hora')


class OrdemServicoProduto(BaseModel):
    """
    Model para produtos utilizados na ordem de serviço.
    
    Representa produtos/peças utilizados na execução do serviço.
    """
    
    __tablename__ = 'ordem_servico_produtos'
    
    # Relacionamento com ordem de serviço
    ordem_servico_id = db.Column(db.Integer, db.ForeignKey('ordem_servico.id'), nullable=False)
    ordem_servico = db.relationship('OrdemServico', backref='produtos_utilizados')
    
    # Relacionamento com produto (opcional - pode ser produto não cadastrado)
    produto_id = db.Column(db.Integer, db.ForeignKey('produtos.id'), nullable=True)
    produto = db.relationship('Produto', backref='ordens_servico')
    
    # Dados do produto
    descricao = db.Column(db.String(200), nullable=False)
    quantidade = db.Column(db.Numeric(10, 3), default=1.000)
    valor_unitario = db.Column(db.Numeric(10, 2), default=0.00)
    valor_total = db.Column(db.Numeric(10, 2), default=0.00)
    
    def __repr__(self):
        return f'<OrdemServicoProduto {self.descricao}: {self.quantidade}x>'
    
    def calcular_total(self):
        """Calcula valor total do produto."""
        if self.quantidade and self.valor_unitario:
            self.valor_total = Decimal(str(self.quantidade)) * Decimal(str(self.valor_unitario))
        else:
            self.valor_total = Decimal('0.00')


class OrdemServicoParcela(BaseModel):
    """
    Model para parcelas da ordem de serviço.
    
    Quando a ordem é parcelada, cada parcela tem sua data
    de vencimento e valor.
    """
    
    __tablename__ = 'ordem_servico_parcelas'
    
    # Relacionamento com ordem de serviço
    ordem_servico_id = db.Column(db.Integer, db.ForeignKey('ordem_servico.id'), nullable=False)
    ordem_servico = db.relationship('OrdemServico', 
                                     backref=db.backref('parcelas', 
                                                        lazy='select',
                                                        order_by='OrdemServicoParcela.numero_parcela'))
    
    # Dados da parcela
    numero_parcela = db.Column(db.Integer, nullable=False)
    data_vencimento = db.Column(db.Date, nullable=False)
    valor = db.Column(db.Numeric(10, 2), nullable=False)
    pago = db.Column(db.Boolean, default=False)
    data_pagamento = db.Column(db.Date)
    
    def __repr__(self):
        return f'<OrdemServicoParcela {self.numero_parcela}: R$ {self.valor}>'
    
    @property
    def status_parcela(self):
        """Retorna status da parcela."""
        if self.pago:
            return 'paga'
        elif self.data_vencimento < date.today():
            return 'vencida'
        else:
            return 'pendente'
    
    @property
    def status_cor(self):
        """Retorna cor do status da parcela."""
        cores = {
            'paga': 'success',
            'vencida': 'danger',
            'pendente': 'warning'
        }
        return cores.get(self.status_parcela, 'secondary')


class OrdemServicoAnexo(BaseModel):
    """
    Model para anexos da ordem de serviço.
    
    Armazena informações sobre arquivos anexados
    à ordem de serviço (imagens, documentos, etc.).
    """
    
    __tablename__ = 'ordem_servico_anexos'
    
    # Relacionamento com ordem de serviço
    ordem_servico_id = db.Column(db.Integer, db.ForeignKey('ordem_servico.id'), nullable=False)
    ordem_servico = db.relationship('OrdemServico', 
                                     backref=db.backref('anexos', 
                                                        order_by='OrdemServicoAnexo.criado_em, OrdemServicoAnexo.id'))
    
    # Dados do arquivo
    nome_original = db.Column(db.String(255), nullable=False)
    nome_arquivo = db.Column(db.String(255), nullable=False)  # nome salvo no servidor
    tipo_arquivo = db.Column(db.String(50), nullable=False)  # image, document
    mime_type = db.Column(db.String(100))
    tamanho = db.Column(db.Integer)  # em bytes
    caminho = db.Column(db.String(500), nullable=False)
    conteudo = db.Column(db.LargeBinary)  # Conteúdo do arquivo em BLOB (para Render)
    
    def __repr__(self):
        return f'<OrdemServicoAnexo {self.nome_original}>'
    
    @property
    def tamanho_formatado(self):
        """Retorna tamanho formatado em KB ou MB."""
        if not self.tamanho:
            return "0 KB"
        
        if self.tamanho < 1024:
            return f"{self.tamanho} B"
        elif self.tamanho < 1024 * 1024:
            return f"{self.tamanho / 1024:.1f} KB"
        else:
            return f"{self.tamanho / (1024 * 1024):.1f} MB"
    
    @property
    def icone(self):
        """Retorna ícone baseado no tipo de arquivo."""
        if self.tipo_arquivo == 'image':
            return 'fas fa-image text-success'
        elif self.mime_type:
            if 'pdf' in self.mime_type:
                return 'fas fa-file-pdf text-danger'
            elif 'word' in self.mime_type or 'document' in self.mime_type:
                return 'fas fa-file-word text-primary'
            elif 'excel' in self.mime_type or 'spreadsheet' in self.mime_type:
                return 'fas fa-file-excel text-success'
            elif 'text' in self.mime_type:
                return 'fas fa-file-alt text-secondary'
        
        return 'fas fa-file text-muted'


# ===== EVENTOS PARA RECÁLCULO AUTOMÁTICO =====

@event.listens_for(OrdemServico, 'before_insert')
@event.listens_for(OrdemServico, 'before_update')
def recalcular_valor_total(mapper, connection, target):
    """
    Recalcula automaticamente o valor_total antes de salvar.
    Garante que o valor exibido esteja sempre atualizado.
    """
    # Usar os valores já calculados pelas properties
    servicos = Decimal(str(target.valor_total_servicos or 0))
    produtos = Decimal(str(target.valor_total_produtos or 0))
    desconto = Decimal(str(target.valor_desconto or 0))
    target.valor_total = float(servicos + produtos - desconto)


class ReconhecimentoReceitaOS(BaseModel):
    """Etapa efetivamente executada, independente de parcelas e extratos."""
    __tablename__ = 'os_receita_etapas'
    __table_args__ = (
        db.UniqueConstraint('chave_operacao', name='uq_os_receita_etapa_operacao'),
        db.CheckConstraint('valor > 0', name='ck_os_receita_etapa_valor_positivo'),
    )
    ordem_servico_id = db.Column(db.Integer, db.ForeignKey('ordem_servico.id'), nullable=False, index=True)
    data_competencia = db.Column(db.Date, nullable=False, index=True)
    descricao = db.Column(db.String(255), nullable=False)
    valor = db.Column(db.Numeric(12, 2), nullable=False)
    usuario = db.Column(db.String(100), nullable=False)
    chave_operacao = db.Column(db.String(64), nullable=False)
    usuario_estorno = db.Column(db.String(100))
    motivo_estorno = db.Column(db.Text)
    data_estorno = db.Column(db.DateTime)
    ordem_servico = db.relationship('OrdemServico', backref='etapas_receita')


# Smart Finance: registrar protecoes ORM apos definir os models.
from app.ordem_servico import receita_protecao_contratual  # noqa: E402,F401
