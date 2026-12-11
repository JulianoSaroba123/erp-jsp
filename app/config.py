import os
from dotenv import load_dotenv
from datetime import timedelta

# Carrega variáveis do arquivo .env (para ambiente local)
load_dotenv()


def _engine_options_with_optional_prepare_threshold(base_options, database_uri):
    """Keep generic engine options, only injecting prepare_threshold for PostgreSQL drivers."""
    options = dict(base_options)
    connect_args = dict(options.get("connect_args", {}))
    db_uri = (database_uri or "").lower()
    is_postgres = db_uri.startswith("postgresql+psycopg://") or db_uri.startswith("postgresql+psycopg2://")

    if is_postgres:
        connect_args["prepare_threshold"] = None
    else:
        connect_args.pop("prepare_threshold", None)

    if connect_args:
        options["connect_args"] = connect_args
    else:
        options.pop("connect_args", None)
    return options

class Config:
    """Configuração base do aplicativo"""
    
    # Banco de dados
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL")
    
    if SQLALCHEMY_DATABASE_URI:
        # Produção: Usa PostgreSQL do Render
        # Corrige URL para usar psycopg (v3) - psycopg2-binary tem DLL issue no Python 3.13/Windows
        if SQLALCHEMY_DATABASE_URI.startswith("postgres://"):
            SQLALCHEMY_DATABASE_URI = SQLALCHEMY_DATABASE_URI.replace("postgres://", "postgresql+psycopg://", 1)
        elif SQLALCHEMY_DATABASE_URI.startswith("postgresql://"):
            SQLALCHEMY_DATABASE_URI = SQLALCHEMY_DATABASE_URI.replace("postgresql://", "postgresql+psycopg://", 1)
        # Se já tem "+psycopg", mantém como está
    else:
        # Desenvolvimento: Usa SQLite local
        basedir = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))
        SQLALCHEMY_DATABASE_URI = f'sqlite:///{os.path.join(basedir, "erp.db")}'
        print("⚠️  DATABASE_URL não encontrada. Usando SQLite local: erp.db")
    
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # Chave secreta FIXA - crítica para manter sessões entre reinicializações
    SECRET_KEY = os.getenv("SECRET_KEY", "jsp_chave_secreta_local_fixa_2026")
    
    # API Distribuidor de Kits Fotovoltaicos
    DISTRIBUIDOR_API_URL = os.getenv("DISTRIBUIDOR_API_URL", "https://api.distribuidor.com/v1")
    DISTRIBUIDOR_API_TOKEN = os.getenv("DISTRIBUIDOR_API_TOKEN", "")
    DISTRIBUIDOR_API_TIMEOUT = int(os.getenv("DISTRIBUIDOR_API_TIMEOUT", "30"))
    
    # Configurações gerais
    DEBUG = False
    TESTING = False
    _BASE_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
        'pool_recycle': 300,
        'pool_timeout': 20,
        'max_overflow': 0,
    }
    SQLALCHEMY_ENGINE_OPTIONS = _engine_options_with_optional_prepare_threshold(
        _BASE_ENGINE_OPTIONS,
        SQLALCHEMY_DATABASE_URI,
    )
    
    # Configurações de sessão
    PERMANENT_SESSION_LIFETIME = timedelta(hours=2)
    SESSION_COOKIE_SECURE = False  # True em produção com HTTPS
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'

class DevelopmentConfig(Config):
    """Configuração para desenvolvimento"""
    DEBUG = True
    SMART_FINANCE_RECEITA_UI = os.getenv('JSP_SF_RECEITA_UI', '').strip().lower() == 'true'
    SMART_FINANCE_PREVIA_UI = os.getenv('JSP_SF_PREVIA_UI', '').strip().lower() == 'true'
    SMART_FINANCE_APROVACAO_UI = os.getenv('JSP_SF_APROVACAO_UI', '').strip().lower() == 'true'
    SMART_FINANCE_V11_UI = os.getenv('JSP_SF_V11_UI', '').strip().lower() == 'true'
    SMART_FINANCE_DRE_PREVIEW = os.getenv('JSP_SF_DRE_PREVIEW', '').strip().lower() == 'true'
    SQLALCHEMY_ECHO = False  # True para ver SQL queries
    
    # Desabilitar cache de templates para desenvolvimento
    TEMPLATES_AUTO_RELOAD = True
    SEND_FILE_MAX_AGE_DEFAULT = 0
    
    # Configurações específicas do Jinja2 para desenvolvimento
    JINJA2_AUTO_RELOAD = True
    
    # Flask server configuration for URL building
    SERVER_NAME = None  # Allow any host
    APPLICATION_ROOT = '/'
    PREFERRED_URL_SCHEME = 'http'

class ProductionConfig(Config):
    """Configuração para produção"""
    DEBUG = False
    # Apenas Smart Finance bancário, desligado por padrão.
    SMART_FINANCE_BANCARIO_PRODUCAO = True
    SMART_FINANCE_PREVIA_UI = os.getenv('JSP_SF_PREVIA_UI', '').strip().lower() == 'true'
    SMART_FINANCE_APROVACAO_UI = os.getenv('JSP_SF_APROVACAO_UI', '').strip().lower() == 'true'
    SMART_FINANCE_V11_UI = os.getenv('JSP_SF_V11_UI', '').strip().lower() == 'true'
    SESSION_COOKIE_SECURE = True
    WTF_CSRF_ENABLED = True
    
    # Configurações específicas de produção
    _BASE_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
        'pool_recycle': 3600,
        'pool_timeout': 30,
        'max_overflow': 20,
        'pool_size': 10,
    }
    SQLALCHEMY_ENGINE_OPTIONS = _engine_options_with_optional_prepare_threshold(
        _BASE_ENGINE_OPTIONS,
        Config.SQLALCHEMY_DATABASE_URI,
    )

class TestingConfig(Config):
    """Configuração para testes"""
    TESTING = True
    SMART_FINANCE_RECEITA_UI = os.getenv('JSP_SF_RECEITA_UI', '').strip().lower() == 'true'
    SMART_FINANCE_PREVIA_UI = os.getenv('JSP_SF_PREVIA_UI', '').strip().lower() == 'true'
    SMART_FINANCE_APROVACAO_UI = os.getenv('JSP_SF_APROVACAO_UI', '').strip().lower() == 'true'
    SMART_FINANCE_V11_UI = os.getenv('JSP_SF_V11_UI', '').strip().lower() == 'true'
    SMART_FINANCE_DRE_PREVIEW = os.getenv('JSP_SF_DRE_PREVIEW', '').strip().lower() == 'true'
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    WTF_CSRF_ENABLED = False

    # Sobrescrever engine options para SQLite (sem parâmetros PostgreSQL)
    SQLALCHEMY_ENGINE_OPTIONS = {
        'pool_pre_ping': True,
        # SQLite em memória não precisa de pool_recycle, prepare_threshold, etc.
    }

# Mapeamento de configurações
config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': DevelopmentConfig
}


def resolver_configuracao_flask(config_name=None, environ=None):
    """Seleciona o perfil Flask sem habilitar debug por omissão.

    Produção é o padrão seguro. Desenvolvimento e testes exigem seleção
    explícita; no Render, qualquer perfil diferente de produção é bloqueado.
    Esta função não acessa banco nem modifica variáveis de ambiente.
    """
    ambiente = os.environ if environ is None else environ
    perfil = config_name if config_name is not None else ambiente.get("FLASK_ENV")
    perfil = str(perfil).strip().lower() if perfil else "production"

    if perfil not in config or perfil == "default":
        raise RuntimeError("Perfil Flask inválido ou inseguro. Use production, development ou testing.")

    render_ativo = (
        str(ambiente.get("RENDER", "")).strip().lower() in ("true", "1", "yes")
        or bool(ambiente.get("RENDER_SERVICE_ID"))
    )
    if render_ativo and perfil != "production":
        raise RuntimeError(
            "Configuração insegura bloqueada: Render exige FLASK_ENV=production."
        )

    return perfil