"""Issue #18 fixtures: CI launcher coverage, honest workflow cards, unindexed IaC/OTEL hints, API errors.

The fixture approximates a Python + Azure DevOps / GitHub Actions observability repository using only
synthetic files. Nothing here analyses collector, OpenTelemetry or infrastructure files.
"""
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from org_context import cli
from org_context.capabilities import find_capabilities
from org_context.ci_installs import ci_install_declarations
from org_context.inventory_context import Context, EVIDENCE_KINDS
from org_context.mcp_server import Session
from org_context.discovery import call as discovery_call

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = 'azure-monitor-ingestion==1.0.3\nPyYAML==6.0.1\nopenai==1.30.0\n'
AZURE = (
    'trigger: none\nsteps:\n'
    '- script: python -m pip install -r requirements.txt\n'
    '- script: |\n'
    '    az deployment group create --template-file infra/main.bicep\n'
    '    cp collector/config.azure.yaml $(Build.ArtifactStagingDirectory)/config.yaml\n'
    '    az containerapp update --name app --image registry.example/app:1\n'
)
AZURE_EXTRA = 'steps:\n- script: py -m pip install --disable-pip-version-check -r requirements.txt\n'
GITHUB = 'name: ci\non: push\njobs:\n  t:\n    steps:\n    - run: pip install PyYAML\n    - run: pip install -r requirements.txt\n'


def extract(text, flavor='github'):
    notes = Counter()
    rows = ci_install_declarations(text, flavor, 'ci-install:x', notes)
    return [(r[0], r[1], r[2]) for r in rows], notes


def steps(command):
    return 'jobs:\n  t:\n    steps:\n    - run: %s\n' % command


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / 'observability'
        self.repo.mkdir()
        for name, text in (
            ('requirements.txt', REQUIREMENTS),
            ('azure-pipelines.yml', AZURE),
            ('azure-pipelines-extra.yml', AZURE_EXTRA),
            ('.github/workflows/ci.yml', GITHUB),
            ('README.md', '# observability\n'),
        ):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        self.db_path = self.root / 'inventory.sqlite'
        self.db = cli.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.result = cli.scan(self.db, self.repo)
        self.pid = self.result['project_id']
        self.context = Context(self.db_path)
        self.addCleanup(self.context.close)

    def card(self, **extra):
        return self.context.call('project_card', {'project_id': self.pid, **extra})

    def omitted(self, path):
        return {x['reason']: x['count'] for x in self.result['coverage']['omitted_declarations'] if x['path'] == path}


class LauncherCoverageTests(Fixture):  # P1: py -m pip
    def test_requirements_installs_are_counted_for_every_pip_style(self):
        for path in ('azure-pipelines.yml', 'azure-pipelines-extra.yml', '.github/workflows/ci.yml'):
            self.assertEqual(self.omitted(path).get('ci_install_requirements_file'), 1, path)
        self.assertIn('azure-pipelines-extra.yml', self.result['coverage']['checked'])

    def test_packages_still_come_from_requirements_txt(self):
        runtime = {d['name'] for d in self.card()['dependencies'] if d['scope'] == 'runtime'}
        self.assertEqual(runtime, {'azure-monitor-ingestion', 'pyyaml', 'openai'})
        ci = {(d['name'], d['scope']) for d in self.card()['dependencies'] if d['scope'].startswith('ci-install:')}
        self.assertEqual(ci, {('pyyaml', 'ci-install:.github/workflows/ci.yml')})

    def test_launcher_variants(self):
        for command in ('py -m pip install -r r.txt', 'py -3 -m pip install -r r.txt', 'py -3.11 -m pip install -r r.txt',
                        'py -3.11-64 -m pip install -r r.txt', 'py.exe -m pip install -r r.txt',
                        'py -V:3.11 -m pip install -r r.txt', 'python3.11 -m pip install -r r.txt',
                        'python.exe -m pip install -r r.txt', 'pip3.11 install -r r.txt',
                        'py -m pip install --disable-pip-version-check -r r.txt'):
            rows, notes = extract(steps(command))
            self.assertEqual((rows, dict(notes)), ([], {'ci_install_requirements_file': 1}), command)

    def test_launcher_packages_are_stored(self):
        rows, _ = extract(steps('py -3.11 -m pip install requests==2.31'))
        self.assertEqual(rows, [('python', 'requests', '==2.31')])
        rows, _ = extract('steps:\n- script: py -m pip install --upgrade pip\n', 'azure')
        self.assertEqual(rows, [('python', 'pip', '')])

    def test_unrecognised_launchers_stay_uncounted(self):
        for command in ('/usr/bin/python -m pip install x', 'uv run pip install x', 'poetry run pip install x',
                        'py -m pytest', 'pipenv install x', 'conda install x'):
            self.assertEqual(extract(steps(command)), ([], Counter()), command)


class WorkflowCardTests(Fixture):  # P1: empty references are not "no deploy"
    def test_card_lists_workflows_with_explicit_flags(self):
        card = self.card()
        workflows = [e for e in card['evidence'] if e['kind'] == 'workflow']
        self.assertEqual(len(workflows), 3)
        self.assertEqual(card['coverage']['workflow_body_semantics'], 'lexical_references_only')
        self.assertIs(card['coverage']['deploy_steps_classified'], False)
        for e in workflows:
            self.assertIs(e['workflow_body']['deploy_steps_not_classified'], True)
            self.assertIn('does not mean the pipeline does not deploy', e['workflow_body']['note'])
            self.assertTrue(any('deploy steps' in x for x in e['workflow_body']['not_extracted']))
        azure = next(e for e in workflows if e['path'] == 'azure-pipelines.yml')
        self.assertEqual(azure['workflow_declarations']['references'], [])
        self.assertIs(azure['workflow_declarations']['deploy_steps_not_classified'], True)
        self.assertEqual(azure['workflow_declarations']['body_semantics'], 'lexical_references_only')

    def test_path_mentions_are_lexical_and_non_authoritative(self):
        card = self.card(evidence_path='azure-pipelines.yml')
        body = card['evidence'][0]['workflow_body']
        self.assertEqual({(m['path'], m['kind']) for m in body['path_mentions']},
                         {('infra/main.bicep', 'bicep'), ('collector/config.azure.yaml', 'collector_config')})
        self.assertIn('not execution', body['path_mentions_semantics'])
        self.assertEqual(self.card(evidence_path='azure-pipelines-extra.yml')['evidence'][0]['workflow_body']['path_mentions'], [])
        self.assertEqual(self.card()['coverage']['workflow_path_mentions'], 'recorded')

    def test_mentions_are_bounded_and_skip_urls_variables_and_comments(self):
        from org_context.coverage_hints import path_mentions
        lines = ''.join('    az deployment group create -f infra/m%d.bicep\n' % i for i in range(30))
        mentions, over = path_mentions('steps:\n- script: |\n' + lines)
        self.assertEqual((len(mentions), over), (20, 10))
        text = ('curl https://example.com/collector/config.yaml\n$(Dir)/a.bicep ${{ x }}/b.bicep\n'
                '# infra/commented.bicep\nbicep ../../up.bicep\n')
        self.assertEqual(path_mentions(text)[0], [])

    def test_no_secret_like_text_is_recorded_as_a_mention(self):
        payload = json.dumps(self.card()['evidence'])
        self.assertNotIn('registry.example', payload)

    def test_old_snapshot_without_mentions_says_rescan(self):
        coverage = json.loads(self.db.execute('SELECT payload FROM scan_coverage').fetchone()[0])
        coverage.pop('workflow_path_mentions_by_path')
        with self.db:
            self.db.execute('UPDATE scan_coverage SET payload=?', (json.dumps(coverage),))
        card = Context(self.db_path)
        self.addCleanup(card.close)
        result = card.call('project_card', {'project_id': self.pid})
        self.assertEqual(result['coverage']['workflow_path_mentions'], 'unknown; rescan required')
        self.assertIs(result['coverage']['deploy_steps_classified'], False)
        workflow = next(e for e in result['evidence'] if e['kind'] == 'workflow')
        self.assertEqual(workflow['workflow_body']['path_mentions'], 'unknown; rescan required')


class NotIndexedHintTests(Fixture):  # P1: OTEL / IaC wall
    def test_card_suggests_unscanned_paths_without_claiming_them(self):
        hint = self.card()['coverage']['not_indexed_path_patterns_suggested']
        self.assertIn('collector/**/*.yaml', hint['patterns'])
        self.assertIn('infra/**/*.bicep', hint['patterns'])
        self.assertIn('**/otel*.yaml', hint['patterns'])
        self.assertIn('NOT scan results', hint['semantics'])
        self.assertIn('OpenAPI/IaC analysis', self.result['coverage']['unsupported'])
        self.assertEqual(self.result['capability_count'], 0)

    def test_no_hint_without_workflows_or_with_indexed_capabilities(self):
        (self.repo / 'azure-pipelines.yml').unlink()
        (self.repo / 'azure-pipelines-extra.yml').unlink()
        (self.repo / '.github' / 'workflows' / 'ci.yml').unlink()
        cli.scan(self.db, self.repo)
        self.assertNotIn('not_indexed_path_patterns_suggested', self.card()['coverage'])

    def test_empty_find_capabilities_cannot_be_read_as_absence(self):
        for query in ('otel', 'collector', 'bicep'):
            result = find_capabilities(self.context, {'query': query})
            self.assertEqual(result['results'], [])
            text = ' '.join(result['unknowns'])
            self.assertIn('not evidence that a capability', text)
            self.assertIn('does not exist', text)
            self.assertIn('collector YAML, Bicep', text)
            self.assertIn('collector/**/*.yaml', result['not_indexed_path_patterns_suggested']['patterns'])

    def test_collector_yaml_is_never_indexed_as_a_capability(self):
        (self.repo / 'collector').mkdir()
        (self.repo / 'collector' / 'config.azure.yaml').write_text('receivers:\n  otlp: {}\n', encoding='utf-8')
        result = cli.scan(self.db, self.repo)
        self.assertEqual(result['capability_count'], 0)
        self.assertNotIn('collector/config.azure.yaml', result['coverage']['checked'])


class TechnologyMatchingTests(Fixture):  # P2: exact token, near-miss hints
    def find(self, technology, **extra):
        return discovery_call(self.context, 'find_projects_using', {'technology': technology, **extra})

    def test_exact_name_matches_and_documents_how(self):
        result = self.find('azure-monitor-ingestion')
        self.assertEqual([r['name'] for r in result['results']], ['azure-monitor-ingestion'])
        self.assertIn('exact declared package name', result['matching'])
        self.assertEqual([r['name'] for r in self.find('Azure_Monitor.Ingestion')['results']], ['azure-monitor-ingestion'])

    def test_shorthand_is_empty_with_near_miss_hint_not_a_match(self):
        result = self.find('azure-monitor')
        self.assertEqual(result['results'], [])
        names = [(n['ecosystem'], n['name']) for n in result['near_miss_hints']['names']]
        self.assertEqual(names, [('python', 'azure-monitor-ingestion')])
        self.assertIn('not matches', result['near_miss_hints']['semantics'])
        self.assertIn('not on a product or technology family', ' '.join(result['unknowns']))

    def test_product_family_without_a_package_has_no_hints(self):
        result = self.find('opentelemetry')
        self.assertEqual(result['results'], [])
        self.assertEqual(result['near_miss_hints']['names'], [])
        self.assertIn('does not mean the product is unused', ' '.join(result['unknowns']))

    def test_hints_respect_ecosystem_wildcards_and_paging(self):
        self.assertEqual(self.find('azure-monitor', ecosystem='npm')['near_miss_hints']['names'], [])
        self.assertEqual(self.find('%')['near_miss_hints']['names'], [])
        self.assertEqual(self.find('a_b%c')['near_miss_hints']['names'], [])
        self.assertNotIn('near_miss_hints', self.find('azure-monitor', offset=1))
        self.assertNotIn('near_miss_hints', self.find('azure-monitor-ingestion'))


class ApiFootgunTests(Fixture):  # P3
    def test_evidence_kind_error_lists_kinds_and_where_dependencies_are(self):
        with self.assertRaises(ValueError) as caught:
            self.card(evidence_kind='dependency')
        message = str(caught.exception)
        for kind in EVIDENCE_KINDS:
            self.assertIn(kind, message)
        self.assertIn('dependencies are the root dependencies array', message)

    def test_evidence_limit_error_states_the_maximum(self):
        with self.assertRaisesRegex(ValueError, '1..20'):
            self.card(evidence_limit=21)

    def test_blueprint_extra_property_is_named(self):
        with self.assertRaises(ValueError) as caught:
            self.context.call('get_reference_blueprint', {'project_id': self.pid, 'capability': 'x'})
        self.assertIn('Unexpected properties: capability', str(caught.exception))
        self.assertIn('project_id only', str(caught.exception))
        with self.assertRaisesRegex(ValueError, 'valid project_id'):
            self.context.call('get_reference_blueprint', {'capability': 'x'})

    def test_card_extra_property_is_named_without_echoing_values(self):
        with self.assertRaises(ValueError) as caught:
            self.card(secret_token='VALUE_NOT_ECHOED')
        self.assertIn('secret_token', str(caught.exception))
        self.assertNotIn('VALUE_NOT_ECHOED', str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            self.context.call('project_card', {'project_id': self.pid, 'bad name!': 1})
        self.assertIn('<invalid name>', str(caught.exception))

    def test_single_scan_root_shared_dependencies_is_expected_empty(self):
        result = discovery_call(self.context, 'shared_dependencies', {})
        self.assertEqual(result['groups'], [])
        self.assertIs(result['single_scan_root'], True)
        self.assertIn('Only one scan root', ' '.join(result['unknowns']))

    def test_default_tool_list_has_no_evidence_body_tool(self):
        names = [t['name'] for t in Session(self.context).tools]
        self.assertNotIn('read_evidence', names)
        descriptions = {t['name']: t['description'] for t in Session(self.context).tools}
        self.assertIn('not on a product family', descriptions['find_projects_using'].replace('on the declared package name, ', ''))
        self.assertIn('deploy', descriptions['project_card'])
        self.assertIn('IaC does not exist', descriptions['find_capabilities'])


class SelfTestAndDocsTests(Fixture):
    def test_self_test_prints_tools_and_exits_zero(self):
        done = subprocess.run([sys.executable, '-m', 'org_context.mcp_server', '--db', str(self.db_path), '--self-test'],
                              cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        info = json.loads(done.stdout)
        self.assertIn('find_projects_using', info['tools'])
        self.assertNotIn('read_evidence', info['tools'])

    def test_skill_and_readme_state_the_limits(self):
        skill = (ROOT / 'skills' / 'org-context-discovery' / 'SKILL.md').read_text(encoding='utf-8')
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        for phrase in ('empty `references`', 'not indexed', 'collector', 'exact', 'single scan root', 'evidence_limit',
                       'near_miss_hints', 'Reload Window', '--self-test', '-r', 'does not exist'):
            self.assertIn(phrase, skill, phrase)
        for phrase in ('py -m pip', 'not_indexed_path_patterns_suggested', 'near_miss_hints', '--self-test'):
            self.assertIn(phrase, readme, phrase)


if __name__ == '__main__':
    unittest.main()
