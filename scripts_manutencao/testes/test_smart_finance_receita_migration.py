"""DDL real em banco descartavel, sem importar a aplicacao para aplicar migration."""
import importlib.util
from pathlib import Path
import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.migration import MigrationContext
from alembic.operations import Operations
from scripts_manutencao.testes.test_pr49_migration import engine_migracao, preparar

ROOT = Path(__file__).resolve().parents[2]


def carregar():
    p = ROOT / 'migrations/versions/20261204_01_os_receita_etapas.py'
    spec = importlib.util.spec_from_file_location('sf_receita_migration', p)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def test_cadeia_unico_head():
    cfg = Config(); cfg.set_main_option('script_location', str(ROOT / 'migrations'))
    scripts = ScriptDirectory.from_config(cfg)
    assert scripts.get_heads() == ['20261204_01']
    assert scripts.get_revision('20261204_01').down_revision == '20261109_01'


def snapshot(c):
    return [c.execute(sa.text('SELECT * FROM ' + t + ' ORDER BY id')).all()
            for t in ('ordem_servico','lancamentos_financeiros','extrato_preservado')]


def test_migration_aditiva_reversao_vazia(engine_migracao):
    m = carregar()
    with engine_migracao.begin() as c:
        preparar(c); c.execute(sa.text('INSERT INTO ordem_servico (id) VALUES (1)'))
        antes = snapshot(c); tabelas = set(sa.inspect(c).get_table_names())
        with Operations.context(MigrationContext.configure(c)): m.upgrade()
        assert set(sa.inspect(c).get_table_names()) == tabelas | {'os_receita_etapas'}
        assert c.execute(sa.text('SELECT COUNT(*) FROM os_receita_etapas')).scalar() == 0
        inspector = sa.inspect(c)
        # PostgreSQL expõe também o índice físico da UNIQUE; SQLite não.
        # Validar a restrição separadamente, sem aceitar índices extras arbitrários.
        unicidades = inspector.get_unique_constraints('os_receita_etapas')
        assert {u['name']: u['column_names'] for u in unicidades} == {
            'uq_os_receita_etapa_operacao': ['chave_operacao']}
        indices = {i['name']: i for i in inspector.get_indexes('os_receita_etapas')}
        esperado = {
            'ix_os_receita_etapas_ordem_servico_id': ['ordem_servico_id'],
            'ix_os_receita_etapas_data_competencia': ['data_competencia'],
        }
        if c.dialect.name == 'postgresql':
            suporte = indices.pop('uq_os_receita_etapa_operacao')
            assert suporte['unique']
            assert suporte['column_names'] == ['chave_operacao']
            assert suporte.get('duplicates_constraint') == 'uq_os_receita_etapa_operacao'
        assert set(indices) == set(esperado)
        for nome, colunas in esperado.items():
            assert indices[nome]['column_names'] == colunas
            assert not indices[nome]['unique']
        assert inspector.get_foreign_keys('os_receita_etapas')[0]['referred_table'] == 'ordem_servico'
        assert snapshot(c) == antes
        with Operations.context(MigrationContext.configure(c)): m.downgrade()
        assert set(sa.inspect(c).get_table_names()) == tabelas
        assert snapshot(c) == antes


@pytest.mark.parametrize('ativo',[True,False])
def test_migration_bloqueia_downgrade_com_historico(engine_migracao, ativo):
    m = carregar()
    with engine_migracao.begin() as c:
        preparar(c); c.execute(sa.text('INSERT INTO ordem_servico (id) VALUES (1)'))
        antes = snapshot(c)
        with Operations.context(MigrationContext.configure(c)): m.upgrade()
        c.execute(sa.text("""INSERT INTO os_receita_etapas
            (id,ordem_servico_id,data_competencia,descricao,valor,usuario,chave_operacao,criado_em,atualizado_em,ativo)
            VALUES (1,1,'2026-09-17','Etapa ficticia',123.45,'teste','chave',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,:ativo)"""), {'ativo':ativo})
        with Operations.context(MigrationContext.configure(c)):
            with pytest.raises(RuntimeError,match='Downgrade bloqueado'): m.downgrade()
        assert c.execute(sa.text('SELECT COUNT(*) FROM os_receita_etapas')).scalar() == 1
        assert snapshot(c) == antes
