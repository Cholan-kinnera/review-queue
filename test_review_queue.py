import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import review_queue as build
import review_queue_cli as cli

NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)


def nodes(*items):
    return {'nodes': list(items)}


def issue_ref(number, *names, prs=(), state='OPEN'):
    return {'number': number, 'title': f'Issue {number}', 'state': state, 'repository': {'nameWithOwner': build.FULL},
            'labels': nodes(*({'name': n} for n in names)),
            'closedByPullRequestsReferences': nodes(*({'number': n, 'state': s} for n, s in prs))}


def review(who, state, at='2026-12-21T00:00:00Z', kind='User'):
    return {'state': state, 'submittedAt': at, 'author': {'login': who, '__typename': kind}}


def pr(number=1, *, issues=(), names=(), ci='SUCCESS', failed=(), reviews=(), kind='User', files=('app/a.py',), conclusion='FAILURE', **extra):
    checks = nodes(*({'__typename': 'CheckRun', 'name': n, 'conclusion': conclusion} for n in failed))
    return {'number': number, 'title': f'PR {number}', 'state': 'OPEN', 'isDraft': False, 'createdAt': '2026-12-20T00:00:00Z',
            'mergeable': 'MERGEABLE', 'additions': 5, 'deletions': 5, 'changedFiles': len(files),
            'author': {'login': f'dev{number}', '__typename': kind}, 'labels': nodes(*({'name': n} for n in names)),
            'files': nodes(*({'path': p} for p in files)), 'closingIssuesReferences': nodes(*issues),
            'latestOpinionatedReviews': nodes(*reviews), 'reviews': nodes(*reviews),
            'commits': nodes({'commit': {'committedDate': '2026-12-20T00:00:00Z',
                                         'statusCheckRollup': {'state': ci, 'contexts': checks}}}), **extra}


def issue(number, title, body='', created='2026-12-27T00:00:00Z', **extra):
    return {'number': number, 'title': title, 'body': body, 'state': 'OPEN', 'createdAt': created,
            'author': {'login': 'someone'}, 'labels': nodes(), 'closedByPullRequestsReferences': nodes(), **extra}


def page(prs, issues):
    return build.render(build.analyse(prs, issues, NOW), NOW)


class NextActor(unittest.TestCase):
    def check(self, who, reason, item):
        got, reasons = build.next_actor(item)
        self.assertEqual(got, who)
        self.assertTrue(any(reason in r for r in reasons), reasons)

    def test_each_state(self):
        self.check('maintainer', 'CI passing', pr())
        self.check('maintainer', 'CI still running', pr(ci='PENDING'))
        self.check('blocked', 'Draft', pr(isDraft=True))
        self.check('blocked', 'On hold', pr(names=['On Hold'], ci='FAILURE'))
        self.check('author', 'Merge conflict', pr(mergeable='CONFLICTING'))
        self.check('author', 'CI failing: ruff', pr(ci='FAILURE', failed=['ruff']))
        self.check('author', 'CI failing: slow', pr(ci='FAILURE', failed=['slow'], conclusion='CANCELLED'))
        self.check('author', 'Screencast missing', pr(names=['needs-screencast']))
        self.check('author', 'Changes requested by ann', pr(reviews=[review('ann', 'CHANGES_REQUESTED')]))

    def test_new_commits_return_it_to_the_maintainer(self):
        old = review('ann', 'CHANGES_REQUESTED', '2026-12-19T00:00:00Z')
        self.check('maintainer', 'New commits since ann', pr(reviews=[old]))

    def test_no_ci_or_deleted_author(self):
        item = pr(author=None)
        item['commits'] = nodes({'commit': {'committedDate': '2026-12-20T00:00:00Z', 'statusCheckRollup': None}})
        self.check('maintainer', 'No CI result', item)
        self.assertFalse(build.is_bot(item))


class Queue(unittest.TestCase):
    def test_order(self):
        good = issue_ref(9, 'verified')
        items = [
            pr(6, issues=[good], ci='PENDING', reviews=[review('a', 'APPROVED')]),
            pr(5),
            pr(4, issues=[good], createdAt='2026-12-22T00:00:00Z'),
            pr(3, issues=[good]),
            pr(2, issues=[good], additions=1),
            pr(1, issues=[good], additions=900, reviews=[review('a', 'APPROVED')]),
        ]
        self.assertEqual([p['number'] for p in sorted(items, key=build.queue_key)], [1, 2, 3, 4, 5, 6])

    def test_own_and_bot_approvals_do_not_count(self):
        given = [review('dev1', 'APPROVED'), review('sourcery-ai', 'APPROVED', kind='Bot'), review('b', 'APPROVED')]
        self.assertEqual(build.approvals(pr(1, reviews=given)), 1)

    def test_competing(self):
        shared, done, alone = issue_ref(7), issue_ref(8, prs=[(50, 'MERGED'), (51, 'CLOSED')]), issue_ref(9)
        other = {**issue_ref(7), 'repository': {'nameWithOwner': 'other/repo'}}
        groups = build.competing([pr(1, issues=[shared]), pr(2, issues=[shared]), pr(3, issues=[done]),
                                  pr(4, issues=[alone]), pr(5, issues=[other])])
        self.assertEqual([(i['number'], [p['number'] for p in m], merged) for i, m, merged in groups],
                         [(7, [1, 2], []), (8, [3], [50])])


class Facts(unittest.TestCase):
    def test_tests(self):
        self.assertEqual(build.test_state(pr(files=['app/tests/stable/x.py'])), 'changed')
        self.assertEqual(build.test_state(pr(files=['app/latest/x.py'])), 'missing')
        self.assertEqual(build.test_state(pr(files=['doc/a.rst'])), 'not needed')
        self.assertEqual(build.test_state(pr(changedFiles=300)), 'unknown')

    def test_issue_form(self):
        form = '### How did you find this?\n\nI read the code (no reproduction yet)\n\n### Steps to reproduce\n\n{}\n\n### Next\n\nx'
        self.assertEqual(build.issue_facts(issue(1, 'a', form.format('_No response_'))),
                         ['Steps left empty', 'Author says: I read the code (no reproduction yet)'])
        self.assertEqual(build.issue_facts(issue(1, 'a', form.format('1. Click')))[0], 'Has steps')
        self.assertEqual(build.issue_facts(issue(1, 'a', None)), ['No steps section'])

    def test_related_finds_older_only(self):
        boiler = 'This causes incorrect runtime behavior or inconsistent handling of valid input. ' * 5
        a = issue(1, 'Voucher import crashes on empty price column')
        b = issue(2, 'Crash when voucher import has empty price')
        others = [issue(n, t) for n, t in ((3, 'Dark mode logo is blurry'), (4, 'Speaker email sent twice'))]
        others += [issue(5, 'Skip blank rows', boiler), issue(6, 'Rename badge label', boiler)]
        found = build.related([b, a, others[-1]], [b, a, *others])
        self.assertEqual([o['number'] for _, o in found[2]], [1])
        self.assertEqual(found[1], [])
        self.assertEqual(found[6], [])   # same boilerplate, different subject


class Page(unittest.TestCase):
    def test_hostile_text_is_escaped(self):
        bad = '<script>alert(1)</script>" onmouseover="x {{CSP}}'
        shared = {**issue_ref(7, 'verified'), 'title': bad}
        items = [pr(1, issues=[shared], title=bad), pr(2, issues=[shared], title=bad, names=['Priority: ' + bad]),
                 pr(3, title=bad, ci='FAILURE', failed=[bad])]
        html = page(items, [issue(11, bad, f'### How did you find this?\n\n{bad}\n'), issue(10, bad)])
        self.assertNotIn('<script>alert', html)
        self.assertNotIn('" onmouseover', html)
        self.assertEqual(html.count('<script>'), 1)
        self.assertIn('{{CSP}}', html)

    def test_empty_repo(self):
        self.assertIn('Nothing here right now', page([], []))

    def test_bots_are_separate(self):
        html = page([pr(1, kind='Bot')], [])
        self.assertIn('0 pull requests are ready', html)
        found = build.analyse([pr(1, kind='Bot')], [], NOW)
        self.assertEqual([len(found['lanes'][n]) for n in ('maintainer', 'bots')], [0, 1])

    def test_failed_fetch_keeps_the_old_page(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'index.html'
            out.write_text('last good page')
            failed = subprocess.CompletedProcess([], 1, '', 'HTTP 502')
            with mock.patch.object(build, 'OUT', out), mock.patch.object(build.time, 'sleep'), \
                    mock.patch.object(build.subprocess, 'run', return_value=failed) as run:
                with self.assertRaises(SystemExit) as stopped:
                    build.main()
            self.assertIn('HTTP 502', str(stopped.exception.code))
            self.assertEqual(out.read_text(), 'last good page')
            self.assertGreaterEqual(run.call_count, 2)


class Check(unittest.TestCase):
    def found(self, *names, prs=(), mentions=(), state='OPEN', assignees=()):
        def full(items):
            return nodes(*({'number': n, 'state': s, 'title': f'PR {n}', 'author': {'login': 'x'}} for n, s in items))
        return {**issue(7, 'Broken\x1b[31m thing'), 'state': state, 'labels': nodes(*({'name': n} for n in names)),
                'closedByPullRequestsReferences': full(prs), 'comments': {'totalCount': 2},
                'assignees': nodes(*({'login': a} for a in assignees)),
                'timelineItems': nodes(*({'source': p} for p in full(mentions)['nodes']), {'source': {}})}

    def reasons(self, *args, **kwargs):
        result = cli.check_issue(self.found(*args, **kwargs))
        return result['clear'], ' '.join(r['text'] for r in result['reasons'])

    def test_free_issue_is_clear(self):
        self.assertTrue(self.reasons('verified')[0])

    def test_each_blocker(self):
        for text, args, kwargs in (
                ('not verified', ('not verified',), {}), ('closed', ('verified',), {'state': 'CLOSED'}),
                ('Assigned to ann', ('verified',), {'assignees': ['ann']}), ('On Hold', ('verified', 'On Hold'), {}),
                ('#5', ('verified',), {'prs': [(5, 'OPEN')]})):
            clear, reasons = self.reasons(*args, **kwargs)
            self.assertFalse(clear, text)
            self.assertIn(text, reasons)

    def test_merged_and_mentioning_prs_are_notes(self):
        clear, reasons = self.reasons('verified', prs=[(4, 'MERGED')], mentions=[(6, 'OPEN')])
        self.assertTrue(clear)
        self.assertIn('#4', reasons)
        self.assertIn('#6', reasons)

    def test_closed_prs_are_ignored(self):
        self.assertEqual(self.reasons('verified', prs=[(5, 'CLOSED')], mentions=[(6, 'CLOSED')]), (True, ''))

    def test_terminal_codes_are_removed(self):
        self.assertNotIn('\x1b', cli.clean(cli.check_issue(self.found())['title']))

    def test_page_and_command_line_agree(self):
        prs = [pr(1, additions=50), pr(2, additions=1), pr(3, isDraft=True)]
        found = build.analyse(prs, [], NOW)
        data, html = build.summary(found, NOW), build.render(found, NOW)
        order = [p['number'] for p in data['lanes']['maintainer']]
        self.assertEqual(order, [2, 1])
        self.assertLess(html.index('>PR 2<'), html.index('>PR 1<'))


if __name__ == '__main__':
    unittest.main()
