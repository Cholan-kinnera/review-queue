"""Command line for the review queue. It only reads; it never writes to GitHub."""
import argparse
import json
import re
import sys
import textwrap
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import review_queue as rq
import review_queue_ai as ai

DATA_URL = f'https://{rq.HOME.split("/")[0].lower()}.github.io/{rq.HOME.split("/")[1]}/queue.json'
STOP_LABELS = ('On Hold', 'Discussion Required')

CHECK_QUERY = '''issueOrPullRequest(number:%d){__typename
... on Issue{number title state labels(first:20){nodes{name}} assignees(first:5){nodes{login}} comments{totalCount}
 closedByPullRequestsReferences(first:20,includeClosedPrs:true){nodes{number title state author{login}}}
 timelineItems(last:60,itemTypes:CROSS_REFERENCED_EVENT){nodes{... on CrossReferencedEvent{source{
  ... on PullRequest{number title state author{login} repository{nameWithOwner}}}}}}}
... on PullRequest{%s}}'''


def clean(text):
    """Titles are written by strangers: drop control characters so they can't drive the terminal."""
    return re.sub(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]', ' ', str(text))


def load(live):
    if live:
        now = datetime.now(timezone.utc)
        print('Reading GitHub directly. This takes about a minute.', file=sys.stderr)
        prs, issues, _ = rq.fetch(now)
        return rq.summary(rq.analyse(prs, issues, now), now)
    try:
        with urllib.request.urlopen(DATA_URL, timeout=20) as response:
            return json.load(response)
    except (OSError, ValueError) as error:
        raise RuntimeError(f'Could not read {DATA_URL} ({error}). Try again with --live.') from error


def check_issue(issue):
    """Is this issue free to work on? Every reason carries a link when there is one."""
    names = rq.labels(issue)
    linked = {p['number']: p for p in issue['closedByPullRequestsReferences']['nodes']}
    mentions = {n['source']['number']: n['source'] for n in issue['timelineItems']['nodes']
                if (n.get('source') or {}).get('number')
                and n['source'].get('repository', {}).get('nameWithOwner', rq.FULL) == rq.FULL}
    reasons = []

    def add(text, link=None, blocks=True):
        reasons.append({'text': text, 'url': link, 'blocks': blocks})

    if issue['state'] == 'CLOSED':
        add('The issue is closed')
    if 'verified' not in names:
        add('The issue is not verified, so a pull request from a contributor would be closed automatically')
    for label in STOP_LABELS:
        if label in names:
            add(f'Labelled "{label}"')
    if issue['assignees']['nodes']:
        add('Assigned to ' + ', '.join(a['login'] for a in issue['assignees']['nodes']))
    for n, p in linked.items():
        if p['state'] == 'OPEN':
            add(f'#{n} by {rq.login(p)} is open and says it fixes this: {p["title"]}', rq.url('pull', n))
        elif p['state'] == 'MERGED':
            add(f'#{n} is merged and links this issue. Check what is left: {p["title"]}', rq.url('pull', n), blocks=False)
    for n, p in mentions.items():
        if n not in linked and p['state'] == 'OPEN':
            add(f'#{n} by {rq.login(p)} mentions it. Check whether it is the same work: {p["title"]}', rq.url('pull', n), blocks=False)
    return {'kind': 'issue', 'number': issue['number'], 'title': issue['title'], 'url': rq.url('issues', issue['number']),
            'clear': not any(r['blocks'] for r in reasons), 'reasons': reasons, 'comments': issue['comments']['totalCount']}


def check_pr(pr):
    if pr['state'] != 'OPEN':
        return {'kind': 'pull request', **rq.pr_summary(pr), 'waiting_on': None, 'state': pr['state'].lower(), 'same_issue': []}
    who, why = rq.next_actor(pr)
    others = sorted({p['number'] for i in rq.linked_issues(pr) for p in i['closedByPullRequestsReferences']['nodes']
                     if p['state'] == 'OPEN' and p['number'] != pr['number']})
    return {'kind': 'pull request', **rq.pr_summary(pr, why), 'waiting_on': who, 'state': 'open',
            'same_issue': [rq.url('pull', n) for n in others]}


def check(number):
    found = rq.graphql(rq.in_repo(CHECK_QUERY % (number, rq.PR_FIELDS)))['repository']['issueOrPullRequest']
    return check_issue(found) if found['__typename'] == 'Issue' else check_pr(found)


# ---------- printing ----------

def say(text='', indent=0):
    print(textwrap.fill(clean(text), 100, initial_indent=' ' * indent, subsequent_indent=' ' * indent,
                        break_long_words=False, break_on_hyphens=False))


def show_check(r):
    say(f'#{r["number"]} {r["title"]}')
    say(r['url'], 2)
    print()
    if r['kind'] == 'issue':
        for heading, group in (("Don't start yet:", [x for x in r['reasons'] if x['blocks']]),
                               ('Check first:', [x for x in r['reasons'] if not x['blocks']])):
            if group:
                say(heading)
            for reason in group:
                say(f'- {reason["text"]}', 2)
                if reason['url']:
                    say(reason['url'], 4)
        if r['clear']:
            say('Nothing on GitHub blocks starting this issue.')
        if r['comments']:
            say(f'Read the {r["comments"]} comment(s) too: someone may have claimed it there.')
        return
    say(f'Waiting on: {r["waiting_on"]}' if r['waiting_on'] else f'This pull request is {r["state"]}.')
    for reason in r['reasons']:
        say(f'- {reason}', 2)
    say(f'Approvals: {r["approvals"]} of {rq.APPROVALS_NEEDED}')
    for i in r['issues']:
        say(f'Issue #{i["number"]} ({"verified" if i["verified"] else "not verified"}): {i["url"]}')
    for link in r['same_issue']:
        say(f'Another open pull request fixes the same issue: {link}')


def show_prs(items):
    for place, p in enumerate(items, 1):
        say(f'{place:>3}. {p["title"]}')
        say(p['url'], 5)
        say(f'by {p["author"]}, {p["approvals"]}/{rq.APPROVALS_NEEDED} approvals, +{p["additions"]} -{p["deletions"]}. '
            + '. '.join(p['reasons']), 5)
        for i in p['issues']:
            say(f'Issue: {i["url"]}{"" if i["verified"] else " (not verified)"}', 5)


def show_same(items):
    for g in items:
        say(f'#{g["number"]} {g["title"]}')
        say(g['url'], 2)
        for p in g['pull_requests']:
            say(f'- {p["url"]} by {p["author"]}, {p["approvals"]}/{rq.APPROVALS_NEEDED} approvals, +{p["additions"]} -{p["deletions"]}', 2)
        for link in g['merged']:
            say(f'- already merged: {link}', 2)


def show_issues(items):
    for i in items:
        say(f'#{i["number"]} {i["title"]}')
        say(i['url'], 2)
        say('. '.join(['Verified' if i['verified'] else 'Not verified', *i['facts']]), 2)
        for p in i['pull_requests']:
            say(f'Pull request ({p["state"]}): {p["url"]}', 2)
        for o in i['possibly_related']:
            say(f'Possibly related ({o["state"]}): {o["title"]} {o["url"]}', 2)


def show_basics(items):
    for p in items:
        say(f'#{p["number"]} {p["title"]}')
        say(p['url'], 2)
        say('. '.join(f'{k}: {v}' for k, v in p['missing'].items()), 2)


def show_comparison(c):
    say(f'#{c["issue"]} {c["title"]}')
    say(rq.url('issues', c['issue']), 2)
    print()
    say(f'{c["relationship"].capitalize()}. {c["overview"]}')
    for d in c['differences']:
        print()
        say(f'- {d["text"]}')
        for e in d['evidence']:
            say(f'#{e["pr"]} {e["file"]}: {e["quote"].strip()}', 4)
    print('\nCheck before choosing:')
    for text in c['check_first']:
        say(f'- {text}', 2)
    for number in c['heads']:
        say(rq.url('pull', number, '/files'), 2)
    print()
    say(f'AI-generated on {c["created"][:10]}. {c["claims"]["kept"]} of {c["claims"]["total"]} claims kept after checking their quotes. '
        'A real quote does not prove the conclusion, so read the diffs.')


def compare(args):
    if args.run:
        result = ai.compare(args.number, say=lambda text: print(text, file=sys.stderr))
        if args.save:
            print(f'Saved {ai.save(result, Path("comparisons"))}', file=sys.stderr)
        return result
    for result in load(False).get('comparisons', []):
        if result['issue'] == args.number:
            return result
    raise RuntimeError(f'No published comparison for issue #{args.number}. Add --run to make one with your own Claude account.')


LISTS = {
    'next': ('open pull requests waiting on a maintainer, in review order', lambda d: d['lanes']['maintainer'], show_prs),
    'same': ('open pull requests that fix the same issue', lambda d: d['same_issue'], show_same),
    'issues': ('new issues, with similar older ones', lambda d: d['new_issues'], show_issues),
    'basics': ('pull requests missing an issue, tests, screencast or CI', lambda d: d['missing_basics'], show_basics),
}


def positive(text):
    if not text.lstrip('#').isdecimal() or int(text.lstrip('#')) < 1:
        raise argparse.ArgumentTypeError('must be a number above 0')
    return int(text.lstrip('#'))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='review-queue', description=f'Review queue for {rq.FULL}. Read-only.')
    commands = parser.add_subparsers(dest='command', required=True, metavar='command')
    one = commands.add_parser('check', help='is an issue free to work on, or what is a pull request waiting for')
    one.add_argument('number', type=positive)
    one.add_argument('--json', action='store_true', help='print JSON')
    pair = commands.add_parser('compare', help='AI comparison of the open pull requests for one issue')
    pair.add_argument('number', type=positive, help='issue number')
    pair.add_argument('--run', action='store_true', help='run the agents now, using your own Claude account')
    pair.add_argument('--save', action='store_true', help='with --run: also write comparisons/NUMBER.json')
    pair.add_argument('--json', action='store_true', help='print JSON')
    for name, (text, _, _) in LISTS.items():
        many = commands.add_parser(name, help=text)
        many.add_argument('-n', type=positive, default=10, help='how many to show (default 10)')
        many.add_argument('--live', action='store_true', help='read GitHub now instead of the last published data')
        many.add_argument('--json', action='store_true', help='print JSON')
    args = parser.parse_args(argv)
    try:
        if args.command == 'check':
            result = check(args.number)
            print(json.dumps(result, indent=2)) if args.json else show_check(result)
            return 0 if result.get('clear', True) else 1
        if args.command == 'compare':
            result = compare(args)
            print(json.dumps(result, indent=2)) if args.json else show_comparison(result)
            return 0
        data = load(args.live)
    except (RuntimeError, FileNotFoundError) as error:
        print(f'Command not found: {error.filename}. See the README for what to install.' if isinstance(error, FileNotFoundError) else clean(error), file=sys.stderr)
        return 2
    _, pick, show = LISTS[args.command]
    items = pick(data)
    if args.json:
        print(json.dumps({'updated': data['updated'], 'total': len(items), 'items': items[:args.n]}, indent=2))
        return 0
    show(items[:args.n])
    print()
    say(f'Showing {min(args.n, len(items))} of {len(items)}. Data from {data["updated"]}.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
