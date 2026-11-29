"""Exercise module exit status across the subprocess boundary used by jobs."""
import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from cookdex import data_maintenance

SRC = Path(__file__).resolve().parents[1] / 'src'
FUTURE = 'from __future__ import annotations'
MAIN_GUARD = 'if __name__ == "__main__":'


def _replace_once(source, marker, replacement):
    # str.replace does nothing when the marker is gone, and the real worker would run.
    assert source.count(marker) == 1, f'expected exactly one {marker!r} to inject at'
    return source.replace(marker, replacement)


def _entry_source(module, setup):
    """The module's source with ``setup`` injected just above its __main__ block."""
    # Assigning a name the module no longer has would fake nothing, so check each one.
    real = importlib.import_module(f'cookdex.{module}')
    for name, attribute in re.findall(r'^(\w+)(?:\.(\w+))? = ', setup, re.MULTILINE):
        assert hasattr(real, name), f'{module} has no {name} to replace'
        assert not attribute or hasattr(getattr(real, name), attribute), f'{name} has no {attribute} to replace'
    source = (SRC / 'cookdex' / f'{module}.py').read_text(encoding='utf-8')
    source = _replace_once(source, FUTURE, FUTURE + '\n__package__ = "cookdex"')
    return _replace_once(source, MAIN_GUARD, setup + '\n' + MAIN_GUARD)


@pytest.mark.parametrize(('module', 'manager', 'args', 'failure_key'), [
    ('recipe_deduplicator', 'RecipeDeduplicator', [], 'failed'),
    ('recipe_junk_filter', 'RecipeJunkFilter', [], 'failed'),
    ('recipe_name_normalizer', 'RecipeNameNormalizer', [], 'failed'),
    ('recipe_reimporter', 'RecipeReimporter', [], 'failed'),
    ('yield_normalizer', 'YieldNormalizer', [], 'failed'),
    ('foods_manager', 'FoodsCleanupManager', ['cleanup'], 'actions_failed'),
    ('units_manager', 'UnitsCleanupManager', ['cleanup'], 'actions_failed'),
    ('taxonomy_duplicates', 'TaxonomyDuplicatesManager', ['cleanup'], 'actions_failed'),
    ('taxonomy_duplicates', 'TaxonomyDuplicatesManager', ['cleanup'], 'cookbooks_failed'),
    ('taxonomy_duplicates', 'TaxonomyDuplicatesManager', ['cleanup'], 'cookbooks_unchecked'),
])
@pytest.mark.parametrize('failures', [0, 1])
def test_module_exit_status(module, manager, args, failure_key, failures, tmp_path):
    # Replace only the worker's run method: parse real arguments and execute the
    # real __main__ block, without contacting Mealie or writing local reports.
    summary = {'failed': 0, 'actions_failed': 0, 'cookbooks_failed': 0, 'cookbooks_unchecked': 0, failure_key: failures}
    script = tmp_path / 'entry.py'
    script.write_text(_entry_source(module, f'{manager}.run = lambda self: {{"summary": {summary!r}}}'),
                      encoding='utf-8')
    env = {**os.environ, 'PYTHONPATH': str(SRC),
           'MEALIE_URL': 'http://127.0.0.1:1/api', 'MEALIE_API_KEY': 'test-token', 'PYTHONIOENCODING': 'utf-8'}
    result = subprocess.run([sys.executable, str(script), *args], env=env, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == bool(failures), result.stderr
    assert result.stderr == ''


@pytest.mark.parametrize('continue_on_error', [False, True])
def test_pipeline_with_failed_cleanup_subprocess(monkeypatch, tmp_path, continue_on_error):
    # Use the actual dedup worker and main; fail the remote deletion deliberately.
    setup = '''
class Client:
    def __init__(self, **kwargs): pass
    def get_recipes(self):
        return [dict(name=n, slug=n, orgURL="https://example.com/recipe") for n in ("one", "two")]
    def delete_recipe(self, slug): raise RuntimeError("injected deletion failure")
MealieApiClient = Client
resolve_mealie_url = lambda: "http://127.0.0.1:1/api"
resolve_mealie_api_key = lambda **kwargs: "test-token"
resolve_repo_path = lambda path: Path("report.json")
'''
    script = tmp_path / 'dedup.py'
    script.write_text(_entry_source('recipe_deduplicator', setup), encoding='utf-8')
    marker = tmp_path / 'next-stage'
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('DRY_RUN', 'false')
    monkeypatch.setenv('PYTHONIOENCODING', 'utf-8')
    monkeypatch.setenv('PYTHONPATH', str(Path(data_maintenance.__file__).resolve().parents[1]))
    monkeypatch.setattr(data_maintenance, 'stage_command', lambda stage, **kwargs:
                        [sys.executable, str(script), '--apply'] if stage == 'dedup' else
                        [sys.executable, '-c', 'from pathlib import Path; Path("next-stage").touch()'])
    results = data_maintenance.run_pipeline(['dedup', 'names'], continue_on_error=continue_on_error,
                                            apply_cleanups=True)
    assert results[0].exit_code == 1
    assert json.loads((tmp_path / 'report.json').read_text(encoding='utf-8'))['summary']['failed'] == 1
    assert marker.exists() == continue_on_error

@pytest.mark.parametrize('module,setup,args', [
    ('slug_repair', '''
MealieApiClient.get_recipes = lambda self: [{"id":"id", "name":"Soup", "slug":"old-soup"}]
apply_api_fixes = lambda *a, **kw: (0, FAILURES)
wants_db = lambda requested: False
''', ['--apply']),
    ('rule_tagger', '''
RecipeRuleTagger.run = lambda self: {"failed": FAILURES}
''', []),
])
@pytest.mark.parametrize('failures', [0, 1])
def test_additional_worker_failure_exit_codes(module, setup, args, failures, tmp_path):
    script = tmp_path / 'entry.py'
    script.write_text(_entry_source(module, setup.replace('FAILURES', str(failures))), encoding='utf-8')
    env = {**os.environ, 'PYTHONPATH': str(SRC), 'COOKDEX_ROOT': str(tmp_path),
           'MEALIE_URL': 'http://127.0.0.1:1/api', 'MEALIE_API_KEY': 'test-token', 'PYTHONIOENCODING': 'utf-8'}
    result = subprocess.run([sys.executable, str(script), *args], env=env, capture_output=True, text=True)
    assert result.returncode == bool(failures), result.stderr
