#!/usr/bin/env python3
"""Frozen Ascend delivery contract black-box judge; no external data."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

A, B, C = (letter * 40 for letter in 'abc')
KINDS = ('ai', 'correctness', 'tests', 'diligence', 'ai_questions')
COACH = set(KINDS) - {'ai'}
SECRET = 'synthetic-inert-diagnostic-canary-9324'
SOURCE = Path(__file__).resolve().parents[1] / "src"
RUN = """
import os, sys
root=os.path.realpath(os.environ['ASCEND_JUDGE_TEMP'])
allowed=os.path.realpath(sys.argv[-1])
def audit(event,args):
    if event.startswith('socket.') or event in ('sqlite3.connect', 'subprocess.Popen', 'os.system'):
        raise RuntimeError('judge denied external effect: ' + event)
    if event == 'open':
        file=args[0]
        if isinstance(file,(str,bytes)):
            path=os.path.realpath(os.fsdecode(file))
            if (path == root or path.startswith(root + os.sep)) and path != allowed:
                raise RuntimeError('judge denied unintended fixture access')
sys.addaudithook(audit)
from ascend.cli import main
main()
"""


def row(kind, state, ref, head=A):
    return dict(kind=kind, state=state, head=head, ref=ref)


def change(id='synth-82', outcome='washington', *ev, head=A):
    return dict(id=id, head=head, outcome_id=outcome, evidence=list(ev))


def doc(changes=(), days=5):
    return dict(schema='ascend-delivery-evidence/1', available_days=days, changes=list(changes))


def run(value, *, missing=False, raw=False):
    with tempfile.TemporaryDirectory(prefix='ascend-judge-') as td:
        root = Path(td)
        home = root/'isolated-home'
        home.mkdir()
        fixture = root/'redacted evidence.json'
        if not missing:
            fixture.write_text(value if raw else json.dumps(value), encoding='utf-8')
        payload = None if missing else fixture.read_bytes()
        env = {k:v for k,v in os.environ.items() if k in ('PATH', 'SYSTEMROOT', 'LANG', 'LC_ALL')}
        env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home/'config'),
                   XDG_DATA_HOME=str(home/'data'), XDG_CACHE_HOME=str(home/'cache'),
                   ASCEND_JUDGE_TEMP=td, PYTHONPATH=str(SOURCE), PYTHONDONTWRITEBYTECODE='1')
        r = subprocess.run([sys.executable, '-c', RUN, 'report-delivery', '--evidence', str(fixture)],
                           cwd=root, capture_output=True, text=True, env=env, timeout=10)
        expected = {'isolated-home'} | (set() if missing else {'redacted evidence.json'})
        paths = {p.relative_to(root).as_posix() for p in root.rglob('*')}
        if paths != expected or (not missing and fixture.read_bytes() != payload):
            raise AssertionError('offline report created, altered, or removed fixture files')
        return r


class Contract(unittest.TestCase):
    def get(self, value):
        r = run(value)
        self.assertEqual(r.returncode, 0, r.stderr[-700:])
        self.assertEqual(r.stderr, '')
        d = json.loads(r.stdout)
        self.assertEqual(d['schema'], 'ascend-delivery-report/1')
        self.assertEqual(set(d), {'schema', 'changes', 'verified_outcomes', 'verified_per_five_available_days'})
        for c in d['changes']:
            self.assertEqual(set(c), {'id', 'head', 'outcome_id', 'ignored_stale_evidence', 'dimensions', 'coaching'})
            self.assertEqual(set(c['dimensions']), set(KINDS))
            self.assertIs(type(c['ignored_stale_evidence']), int)
            for dimension in c['dimensions'].values():
                self.assertEqual(set(dimension), {'state', 'refs'})
            for item in c['coaching']:
                self.assertEqual(set(item), {'kind', 'message'})
                self.assertTrue(item['message'].strip())
        self.assertIs(type(d['verified_outcomes']), int)
        return d

    def bad(self, value, **kw):
        r = run(value, **kw)
        self.assertEqual(r.returncode, 2, r.stderr[-700:])
        self.assertEqual(r.stdout, '')
        self.assertTrue(r.stderr.strip())
        self.assertNotIn(SECRET, r.stderr)
        self.assertNotIn('Traceback', r.stderr)

    def test_empty_and_unknown_available_days(self):
        self.assertEqual(self.get(doc())['verified_per_five_available_days'], 0)
        d = self.get(doc(days=None))
        self.assertEqual(d['changes'], [])
        self.assertIsNone(d['verified_per_five_available_days'])

    def test_stale_evidence_cannot_certify_and_is_deduplicated(self):
        stale = row('correctness', 'pass', 'archive', B)
        c = change('7', 'unlock', stale, stale, row('ai', 'observed', 'old-ai', C))
        d = self.get(doc([c]))
        self.assertEqual(d['verified_outcomes'], 0)
        a = d['changes'][0]
        self.assertEqual(a['ignored_stale_evidence'], 2)
        self.assertEqual(a['dimensions'], {kind: dict(state='unknown', refs=[]) for kind in KINDS})
        self.assertCountEqual([i['kind'] for i in a['coaching']], COACH)
        self.assertTrue(all(i['message'].rstrip().endswith('?') for i in a['coaching']))

    def test_head_binding_also_ignores_a_stale_failure(self):
        c = change('7', 'unlock', row('correctness', 'pass', 'live', B),
                   row('correctness', 'fail', 'archive', A), head=B)
        d = self.get(doc([c], 2.5))
        self.assertEqual(d['changes'][0]['head'], B)
        self.assertEqual(d['changes'][0]['dimensions']['correctness'], dict(state='pass', refs=['live']))
        self.assertEqual(d['verified_outcomes'], 1)
        self.assertEqual(d['verified_per_five_available_days'], 2)

    def test_dimensions_precedence_matching_refs_and_explicit_na(self):
        c = change('7', 'grant',
            row('ai','observed','b'), row('ai','declared','a'), row('ai','not_applicable','c'),
            row('tests','independent','a'), row('tests','present','z'), row('tests','not_applicable','z'),
            row('correctness','pass','accept'), row('correctness','fail','veto'),
            row('diligence','not_applicable','explicit'),
            row('ai_questions','not_applicable','na'), row('ai_questions','observed','risk'))
        d = self.get(doc([c]))
        a = d['changes'][0]
        self.assertEqual(a['dimensions'], {
            'ai': dict(state='observed', refs=['a','b','c']),
            'tests': dict(state='independent', refs=['a','z']),
            'correctness': dict(state='fail', refs=['accept','veto']),
            'diligence': dict(state='not_applicable', refs=['explicit']),
            'ai_questions': dict(state='observed', refs=['na','risk']),
        })
        self.assertEqual(a['coaching'], [])
        self.assertEqual(d['verified_outcomes'], 0)

    def test_aliases_duplicate_ids_and_outcome_level_failure(self):
        c = [change('z8', 'one', row('tests', 'present', 'tests')),
             change('z8', 'one', row('correctness', 'pass', 'actor')),
             change('12', 'one', row('correctness', 'pass', 'handler')),
             change('55', 'two', row('correctness', 'pass', 'migration')),
             change('77', 'two', row('correctness', 'fail', 'observed-regression')),
             change('60', 'three', row('ai', 'observed', 'not-correctness')),
             change('26', 'four', row('correctness', 'not_applicable', 'justified'))]
        d = self.get(doc(c, 8))
        self.assertEqual([a['id'] for a in d['changes']], ['12','26','55','60','77','z8'])
        self.assertEqual(d['changes'][-1]['dimensions']['tests']['state'], 'present')
        self.assertEqual(d['changes'][-1]['dimensions']['correctness']['state'], 'pass')
        self.assertEqual(d['verified_outcomes'], 1)
        self.assertTrue(math.isclose(d['verified_per_five_available_days'], .625))

    def test_deterministic_bytes_without_writes(self):
        x = row('diligence','observed','baseline')
        y = row('ai_questions','observed','retry')
        left = [change('zz','one',x,y), change('aa','two',x)]
        right = [change('aa','two',x), change('zz','one',y,x)]
        l, r = run(doc(left)), run(doc(right))
        self.assertEqual(l.returncode, 0, l.stderr[-700:])
        self.assertEqual(r.returncode, 0, r.stderr[-700:])
        self.assertEqual(l.stdout, r.stdout)

    def test_duplicate_identity_conflicts(self):
        for other in (change('same','one',head=B), change('same','another')):
            with self.subTest(other=other):
                self.bad(doc([change('same','one'), other]))

    def test_schema_validation_at_all_levels(self):
        c = change()
        ev = row('tests','present','test')
        cases = [
            [], dict(doc(), extra=SECRET), dict(doc(), schema=SECRET),
            {'schema':'ascend-delivery-evidence/1','changes':[]},
            *[doc(days=x) for x in (0,-1,True,'1',[],{})],
            dict(doc(), changes={}),
            *[doc([dict(c, **x)]) for x in ({'extra':SECRET},{'id':''},{'outcome_id':None},
               {'head':A.upper()},{'evidence':{}},{'head':'ssh-short'})],
            *[doc([dict(c,evidence=[dict(ev, **x)])]) for x in ({'extra':SECRET},
               {'state':'pass'},{'kind':SECRET},{'ref':''},{'head':None})],
        ]
        for i, case in enumerate(cases):
            with self.subTest(case=i):
                self.bad(case)
        self.bad('{' + SECRET, raw=True)
        self.bad(None, missing=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('src', type=Path)
    a = p.parse_args()
    SOURCE = a.src.resolve(strict=True)
    unittest.main(argv=[sys.argv[0], '-v'])
