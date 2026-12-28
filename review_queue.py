"""Build a read-only review queue page for one GitHub repository.

Reads public data through `gh api`, applies the rules below and writes
site/index.html. It never writes to GitHub. Rules are explained in README.md.
"""
import base64
import collections
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

OWNER, REPO = 'fossasia', 'eventyay'
FULL = f'{OWNER}/{REPO}'
APPROVALS_NEEDED = 3   # Eventyay: .github/scripts/approval-labels-lib.mjs
NEW_ISSUE_DAYS = 14
HISTORY_DAYS = 180     # how far back "possibly related" looks
DAILY = 30             # days in the opened/merged chart
RELATED_MIN = 0.32     # word-overlap score, chosen by checking real matches by hand
HOME = 'Cholan-kinnera/review-queue'   # where this tool lives
HERE = Path(__file__).parent
OUT = HERE / 'site' / 'index.html'

PR_FIELDS = '''number title state isDraft createdAt mergeable additions deletions changedFiles
headRefOid author{login __typename} labels(first:30){nodes{name color}}
files(first:100){nodes{path}}
closingIssuesReferences(first:5){nodes{number title state repository{nameWithOwner}
  labels(first:20){nodes{name}}
  closedByPullRequestsReferences(first:10,includeClosedPrs:true){nodes{number state}}}}
latestOpinionatedReviews(first:20,writersOnly:true){nodes{state submittedAt author{login __typename}}}
reviews(first:50){nodes{author{login __typename}}}
commits(last:1){nodes{commit{committedDate statusCheckRollup{state contexts(first:100){nodes{
  __typename ... on CheckRun{name conclusion} ... on StatusContext{context state}}}}}}}'''

ISSUE_FIELDS = 'number title body state createdAt author{login} labels(first:20){nodes{name}}'
LINKED_PRS = ' closedByPullRequestsReferences(first:5,includeClosedPrs:true){nodes{number state}}'


# ---------- fetching ----------

REQUESTS = []   # seconds each GitHub request took, for the page's build report


def graphql(query):
    """Run one GraphQL query; retry once, then fail the whole build."""
    started = time.monotonic()
    for attempt in (1, 2):
        try:
            done = subprocess.run(['gh', 'api', 'graphql', '-f', f'query={query}'],
                                  capture_output=True, text=True, timeout=45)
            if done.returncode == 0:
                REQUESTS.append(time.monotonic() - started)
                return json.loads(done.stdout)['data']
            error = done.stderr.strip()
        except subprocess.TimeoutExpired:
            error = 'timed out after 45 s'
        if attempt == 1:
            time.sleep(3)
    raise RuntimeError(f'GitHub query failed twice: {error[:300]}')


def in_repo(selection):
    return f'{{repository(owner:"{OWNER}",name:"{REPO}"){{{selection}}}}}'


def open_pr_numbers():
    after, found = '', []
    while True:
        page = graphql(in_repo(f'pullRequests(states:OPEN,first:100{after}){{pageInfo{{hasNextPage endCursor}} nodes{{number}}}}'))
        page = page['repository']['pullRequests']
        found += [p['number'] for p in page['nodes']]
        if not page['pageInfo']['hasNextPage']:
            return found
        after = f',after:"{page["pageInfo"]["endCursor"]}"'


def fetch_prs(pool, numbers):
    batches = [numbers[i:i + 10] for i in range(0, len(numbers), 10)]
    queries = [in_repo(' '.join(f'p{n}:pullRequest(number:{n}){{{PR_FIELDS}}}' for n in b)) for b in batches]
    return [pr for result in pool.map(graphql, queries) for pr in result['repository'].values()]


def fetch_issues(window):
    """All issues created in one (start, end, fields) window. Windows let us fetch in parallel."""
    start, end, fields = window
    after, found = '', []
    search = f'repo:{FULL} is:issue created:{iso(start)}..{iso(end)}'
    while True:
        page = graphql(f'{{search(type:ISSUE,first:100,query:"{search}"{after}){{issueCount pageInfo{{hasNextPage endCursor}} '
                       f'nodes{{... on Issue{{{fields}}}}}}}}}')['search']
        found += page['nodes']
        if not page['pageInfo']['hasNextPage']:
            if len(found) < page['issueCount']:   # GitHub search stops at 1000 results
                raise RuntimeError(f'Got {len(found)} of {page["issueCount"]} issues for {search}')
            return found
        after = f',after:"{page["pageInfo"]["endCursor"]}"'


def fetch_daily(days):
    """Pull requests opened and merged on each of these days: [(day, opened, merged)]."""
    def count(name, what, day):
        return f'{name}:search(type:ISSUE,first:1,query:"repo:{FULL} is:pr {what}:{day}"){{issueCount}}'
    found = graphql('{' + ' '.join(count(f'o{i}', 'created', d) + count(f'm{i}', 'merged', d) for i, d in enumerate(days)) + '}')
    return [(d, found[f'o{i}']['issueCount'], found[f'm{i}']['issueCount']) for i, d in enumerate(days)]


def fetch(now):
    # Linked PRs are slow to fetch and only shown for new issues, so older windows skip them.
    windows = [(now - timedelta(days=d + 10), now - timedelta(days=d),
                ISSUE_FIELDS + LINKED_PRS * (d < NEW_ISSUE_DAYS)) for d in range(0, HISTORY_DAYS, 10)]
    with ThreadPoolExecutor(4) as pool:
        days = [f'{now - timedelta(days=d):%Y-%m-%d}' for d in range(DAILY, 0, -1)]   # complete days only
        daily = [pool.submit(fetch_daily, days[i:i + 6]) for i in range(0, DAILY, 6)]
        numbers = open_pr_numbers()
        prs = {p['number']: p for p in fetch_prs(pool, numbers)}
        issues = {i['number']: i for found in pool.map(fetch_issues, windows) for i in found}
        # GitHub works out mergeability only when asked, so ask again for the unknown ones.
        unknown = [n for n, p in prs.items() if p['mergeable'] == 'UNKNOWN']
        prs.update({p['number']: p for p in fetch_prs(pool, unknown)})
    return ([p for p in prs.values() if p['state'] == 'OPEN'],
            sorted(issues.values(), key=lambda i: i['number'], reverse=True),
            [row for part in daily for row in part.result()])


# ---------- rules ----------

def iso(moment):
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ')


def login(item):
    return (item.get('author') or {}).get('login') or 'deleted user'


def labels(item):
    return {l['name'] for l in item['labels']['nodes']}


def is_bot(pr):
    return (pr['author'] or {}).get('__typename') == 'Bot'


def linked_issues(pr):
    return [i for i in pr['closingIssuesReferences']['nodes'] if i['repository']['nameWithOwner'] == FULL]


def by_person(review, pr):
    return (review['author'] or {}).get('__typename') == 'User' and login(review) != login(pr)


def approvals(pr):
    # Sourcery's bot has write access and approves PRs; Eventyay does not count it, so neither do we.
    return sum(r['state'] == 'APPROVED' and by_person(r, pr) for r in pr['latestOpinionatedReviews']['nodes'])


def people_reviewed(pr):
    return {login(r) for r in pr['reviews']['nodes'] if by_person(r, pr)}


def ci(pr):
    """Return ('passing' | 'failing' | 'running' | 'none', names of failing checks)."""
    rollup = pr['commits']['nodes'][0]['commit']['statusCheckRollup'] if pr['commits']['nodes'] else None
    if not rollup:
        return 'none', []
    failed = sorted({c.get('name') or c.get('context') for c in rollup['contexts']['nodes']
                     if (c.get('conclusion') or c.get('state')) in
                     ('FAILURE', 'ERROR', 'TIMED_OUT', 'STARTUP_FAILURE', 'ACTION_REQUIRED', 'CANCELLED')})
    if rollup['state'] in ('FAILURE', 'ERROR'):
        return 'failing', failed
    return ('passing' if rollup['state'] == 'SUCCESS' else 'running'), []


def change_requests(pr):
    """Writers whose change request is newer than the last commit, and all who asked."""
    asked = [r for r in pr['latestOpinionatedReviews']['nodes'] if r['state'] == 'CHANGES_REQUESTED']
    last_commit = pr['commits']['nodes'][0]['commit']['committedDate'] if pr['commits']['nodes'] else ''
    return [login(r) for r in asked if r['submittedAt'] > last_commit], [login(r) for r in asked]


def next_actor(pr):
    """Who has to act next, and why: ('blocked' | 'author' | 'maintainer', reasons)."""
    names = labels(pr)
    blocked = ['Draft'] * pr['isDraft'] + ['On hold'] * ('On Hold' in names)
    if blocked:
        return 'blocked', blocked
    todo = []
    if pr['mergeable'] == 'CONFLICTING':
        todo.append('Merge conflict')
    state, failed = ci(pr)
    if state == 'failing':
        more = f' and {len(failed) - 2} more' if len(failed) > 2 else ''
        todo.append('CI failing' + (f': {", ".join(failed[:2])}{more}' if failed else ''))
    if 'needs-screencast' in names:
        todo.append('Screencast missing')
    waiting, asked = change_requests(pr)
    if waiting:
        todo.append(f'Changes requested by {", ".join(waiting)}')
    if todo:
        return 'author', todo
    why = {'passing': 'CI passing', 'running': 'CI still running', 'none': 'No CI result'}[state]
    reasons = [why]
    if pr['mergeable'] == 'UNKNOWN':
        reasons.append('Merge state unknown')
    if asked:
        reasons.append(f'New commits since {", ".join(asked)} asked for changes')
    if 'changes requested' in names:
        reasons.append('Still labelled "changes requested"')
    if not people_reviewed(pr):
        reasons.append('No person has reviewed it')
    return 'maintainer', reasons


def has_verified_issue(pr):
    return any('verified' in labels(i) for i in linked_issues(pr))


def queue_key(pr):
    """Maintainer order. Smaller sorts first; each step only breaks ties in the one before."""
    ready = ci(pr)[0] == 'passing' and pr['mergeable'] == 'MERGEABLE'
    return (not ready, not has_verified_issue(pr), -approvals(pr), pr['additions'] + pr['deletions'], pr['createdAt'])


def competing(prs):
    """Group open PRs that close the same issue: [(issue, prs, merged PR numbers)]."""
    groups = {}
    for pr in prs:
        for issue in linked_issues(pr):
            groups.setdefault(issue['number'], (issue, []))[1].append(pr)
    result = []
    for issue, members in groups.values():
        merged = [p['number'] for p in issue['closedByPullRequestsReferences']['nodes'] if p['state'] == 'MERGED']
        if len(members) > 1 or merged:
            result.append((issue, sorted(members, key=lambda p: p['createdAt']), merged))
    return sorted(result, key=lambda g: (-len(g[1]), -g[0]['number']))


TEST_PATH = re.compile(r'(^|/)(tests?|__tests__)/|(^|/)test_[^/]*\.py$|_test\.py$|\.(test|spec)\.\w+$')
CODE_PATH = re.compile(r'\.(py|js|mjs|ts|vue|jsx|tsx)$')


def test_state(pr):
    paths = [f['path'] for f in pr['files']['nodes']]
    if any(TEST_PATH.search(p) for p in paths):
        return 'changed'
    if pr['changedFiles'] > len(paths):
        return 'unknown'   # GitHub returned only the first 100 files
    return 'missing' if any(CODE_PATH.search(p) for p in paths) else 'not needed'


def basics(pr):
    """Facts for the 'missing basics' table: {column: (text, is_missing)}."""
    issues = linked_issues(pr)
    state = ci(pr)[0]
    tests = test_state(pr)
    return {
        'Linked issue': (', '.join(f'#{i["number"]}' for i in issues) or 'None', not issues),
        'Issue verified': ('Yes' if has_verified_issue(pr) else 'No' if issues else 'No issue',
                           bool(issues) and not has_verified_issue(pr)),
        'Tests': ({'changed': 'Changed', 'missing': 'No change', 'not needed': 'No code changed',
                   'unknown': 'Too many files to tell'}[tests], tests == 'missing'),
        'Screencast': (('Requested', True) if 'needs-screencast' in labels(pr) else ('Not requested', False)),
        'CI': (state.capitalize() if state != 'none' else 'No result', state == 'failing'),
    }


def form_section(body, heading):
    """Text under '### heading' in an issue form, or None when the section is absent."""
    found = re.search(rf'^### {re.escape(heading)}[ \t]*\r?\n(.*?)(?=^### |\Z)', body or '', re.M | re.S)
    return found and found[1].strip()


def issue_facts(issue):
    steps = form_section(issue['body'], 'Steps to reproduce')
    facts = []
    if steps is None:
        facts.append('No steps section')
    elif steps in ('', '_No response_'):
        facts.append('Steps left empty')
    else:
        facts.append('Has steps')
    how = form_section(issue['body'], 'How did you find this?')
    if how and how not in ('Select one', '_No response_'):
        facts.append(f'Author says: {how.splitlines()[0][:80]}')
    return facts


STOP = set('''the and for that this with not are was but from have has when can should would could will
its into than then there their they you your our all any only also does did been being which what where who
how why use used using issue describe find found happen steps reproduce screenshot screencast affected
badly acceptance criteria response local machine tried read code reproduction yet select one eventyay
https http com github img src width height alt image assets user attachments page bug fix feat upgrade add'''.split())


def tokens(text):
    found = (w.removesuffix('s') for w in re.findall(r'[a-z0-9][a-z0-9_]{2,}', text.lower()))
    return [w for w in found if w not in STOP and not w.isdigit()]


def words(issue):
    body = re.sub(r'<!--.*?-->|<[^>]+>|https?://\S+|^###.*$', ' ', issue['body'] or '', flags=re.S | re.M)
    text = f'{issue["title"]} ' * 3 + body[:4000]
    return collections.Counter(tokens(text))


def unit_vectors(docs):
    """TF-IDF: rare words weigh more, and every document is scaled to length 1."""
    seen_in = collections.Counter(w for d in docs.values() for w in d)
    vectors = {}
    for number, doc in docs.items():
        v = {w: (1 + math.log(c)) * math.log(len(docs) / seen_in[w]) for w, c in doc.items()}
        size = math.sqrt(sum(x * x for x in v.values())) or 1
        vectors[number] = {w: x / size for w, x in v.items()}
    return vectors


def related(recent, history):
    """Up to three older issues with similar wording: {number: [(score, issue), ...]}.

    The score averages title similarity and full-text similarity. Many issues repeat the
    same boilerplate paragraphs, so the body alone matched unrelated ones; for the same
    reason the titles must share at least two words.
    """
    titles = unit_vectors({i['number']: collections.Counter(tokens(i['title'])) for i in history})
    texts = unit_vectors({i['number']: words(i) for i in history})

    def overlap(vectors, a, b):
        return sum(x * vectors[b].get(w, 0) for w, x in vectors[a].items())

    result = {}
    # ponytail: compares every recent issue with all history; fine for a few thousand issues
    for issue in recent:
        n = issue['number']
        scored = [((overlap(titles, n, o['number']) + overlap(texts, n, o['number'])) / 2, o) for o in history
                  if o['number'] < n and len(titles[n].keys() & titles[o['number']].keys()) >= 2]
        result[n] = sorted((s for s in scored if s[0] >= RELATED_MIN), key=lambda s: -s[0])[:3]
    return result


# ---------- page ----------

def url(kind, number, tab=''):
    return f'https://github.com/{FULL}/{kind}/{int(number)}{tab}'


def link(kind, number, text=None, tab=''):
    return f'<a href="{url(kind, number, tab)}">{escape(text or f"#{number}")}</a>'


def age(created, now):
    days = (now - datetime.fromisoformat(created.replace('Z', '+00:00'))).days
    return 'today' if days < 1 else '1 day' if days == 1 else f'{days} days'


ICONS = json.loads((HERE / 'web' / 'icons.json').read_text()) if (HERE / 'web').exists() else {}   # not needed by the CLI


def icon(name, cls=''):
    return f'<svg class="i {cls}" viewBox="0 0 16 16" aria-hidden="true">{ICONS[name]}</svg>'


def label_pills(item):
    pills = ''
    for label in item['labels']['nodes']:
        if not label['name'].startswith('approvals:'):   # shown as circles instead
            colour = label.get('color') or ''
            colour = colour if re.fullmatch(r'[0-9a-fA-F]{6}', colour) else '888888'
            pills += f'<span class="pill" style="--c:#{colour}">{escape(label["name"])}</span>'
    return pills


def tags(items, cls=''):
    return ''.join(f'<li class="{cls}">{escape(i)}</li>' for i in items)


def approval_mark(pr):
    count = min(approvals(pr), APPROVALS_NEEDED)
    pips = ''.join(f'<i class="{"on" if n < count else ""}"></i>' for n in range(APPROVALS_NEEDED))
    return f'<span class="pips" role="img" aria-label="{count} of {APPROVALS_NEEDED} approvals" title="{count} of {APPROVALS_NEEDED} approvals">{pips}</span>'


def search_text(item):
    return escape(f'#{item["number"]} {item["title"]} {login(item)}'.lower(), quote=True)


def pr_row(pr, reasons, now, lane):
    n = pr['number']
    facts = ''
    for r in reasons:
        good, bad = r == 'CI passing', lane == 'author'
        facts += f'<li class="{"ok" if good else "warn" if bad else ""}">{icon("check-circle-fill" if good else "alert-fill" if bad else "dot-fill")}{escape(r)}</li>'
    for i in linked_issues(pr):
        verified = 'verified' in labels(i)
        closed = ', already closed' if i['state'] == 'CLOSED' else ''
        facts += (f'<li class="{"ok" if verified else "warn"}">{icon("issue-opened" if i["state"] == "OPEN" else "issue-closed")}'
                  f'{link("issues", i["number"])} {"verified" if verified else "not verified"}{closed}</li>')
    if not linked_issues(pr) and lane != 'bots':
        facts += f'<li class="warn">{icon("alert-fill")}No linked issue</li>'
    state = ('git-pull-request-draft', 'draft') if pr['isDraft'] else ('git-pull-request', 'open')
    return f'''<li class="row" data-text="{search_text(pr)}">{icon(*state)}
<div class="what"><h3>{link("pull", n, pr["title"])}{label_pills(pr)}</h3>
<p class="by">#{n} opened {age(pr["createdAt"], now)}{"" if age(pr["createdAt"], now) == "today" else " ago"} by {escape(login(pr))}</p>
<ul class="facts">{facts}</ul></div>
<div class="side">{approval_mark(pr)}<span class="size"><span class="add">+{pr["additions"]}</span> <span class="del">−{pr["deletions"]}</span></span>
<span class="go">{link("pull", n, "Files", "/files")}{link("pull", n, "Checks", "/checks")}</span></div></li>'''


def rows(items, now, lane):
    if not items:
        return '<p class="empty">Nothing here right now.</p>'
    tag = 'ol' if lane == 'maintainer' else 'ul'
    return f'<{tag} class="rows">{"".join(pr_row(p, why, now, lane) for p, why in items)}</{tag}>'


def group_html(group, now, compared=()):
    issue, members, merged = group
    head = ''.join(f'<th scope="col">{link("pull", p["number"])}<br><span>{escape(login(p))}</span></th>' for p in members)
    lines = [
        ('Title', lambda p: escape(p['title'])),
        ('Waiting on', lambda p: escape(next_actor(p)[0].capitalize())),
        ('Opened', lambda p: f'{p["createdAt"][:16].replace("T", " ")} UTC'),
        ('Lines', lambda p: f'+{p["additions"]} −{p["deletions"]}'),
        ('Files', lambda p: str(p['changedFiles'])),
        ('Tests', lambda p: escape(basics(p)['Tests'][0])),
        ('CI', lambda p: escape(basics(p)['CI'][0])),
        ('Approvals', approval_mark),
        ('Screencast', lambda p: escape(basics(p)['Screencast'][0])),
    ]
    body = ''.join(f'<tr><th scope="row">{name}</th>{"".join(f"<td>{cell(p)}</td>" for p in members)}</tr>'
                   for name, cell in lines)
    note = (f'<p class="note">Already linked to merged {", ".join(link("pull", n) for n in merged)}. '
            'Check whether anything is left to fix.</p>') if merged else ''
    ai = f'. <a class="more" href="#compare-{issue["number"]}">Read the AI comparison</a>' if issue['number'] in compared else ''
    text = ' '.join([search_text(p) for p in members] + [escape(f'#{issue["number"]} {issue["title"]}'.lower(), quote=True)])
    return f'''<article class="box group" data-text="{text}"><header>{icon("issue-opened" if issue["state"] == "OPEN" else "issue-closed", "open" if issue["state"] == "OPEN" else "merged")}<div><h3>{link("issues", issue["number"], issue["title"])}</h3>
<p class="by">Issue #{issue["number"]}, {len(members)} open pull request{"s" if len(members) > 1 else ""}{ai}</p>{note}</div></header>
<div class="scroll" tabindex="0" role="region" aria-label="Pull requests for issue {issue["number"]}"><table><thead><tr><td></td>{head}</tr></thead><tbody>{body}</tbody></table></div></article>'''


def issue_row(issue, similar, now):
    verified = 'verified' in labels(issue)
    prs = issue['closedByPullRequestsReferences']['nodes']
    linked = f'<li>{icon("git-pull-request")}{", ".join(link("pull", p["number"]) + " " + p["state"].lower() for p in prs)}</li>' if prs else ''
    near = ''.join(f'<li>{link("issues", o["number"], o["title"])} <span>#{o["number"]}, {o["state"].lower()}</span></li>' for _, o in similar)
    near = f'<div class="near"><p>{icon("stack")}Possibly related</p><ul>{near}</ul></div>' if near else ''
    opened = age(issue['createdAt'], now)
    return f'''<li class="row" data-text="{search_text(issue)}" data-verified="{str(verified).lower()}">{icon("issue-opened", "open")}
<div class="what"><h3>{link("issues", issue["number"], issue["title"])}{label_pills(issue)}</h3>
<p class="by">#{issue["number"]} opened {opened}{"" if opened == "today" else " ago"} by {escape(login(issue))}</p>
<ul class="facts">{"".join(f"<li>{icon('dot-fill')}{escape(f)}</li>" for f in issue_facts(issue))}{linked}</ul>{near}</div></li>'''


def prose(text):
    """Agent text: escaped first, then `names` in backticks become code."""
    return re.sub(r'`([^`]+)`', r'<code>\1</code>', escape(text))


def comparison_html(c):
    """One agent run: its real timeline, then only the claims whose quotes were found in the diffs."""
    readers, comparer = c['trace'][:-1], c['trace'][-1]
    reading = max(t['seconds'] for t in readers)
    total = reading + comparer['seconds']
    bars = ''.join(
        f'<li><span>{escape(t["agent"])}</span><i style="--from:{start / total:.4f};--to:{t["seconds"] / total:.4f}"></i>'
        f'<b>{t["seconds"]:.0f} s</b><small>{t["tokens_in"] + t["tokens_out"]:,} tokens</small></li>'
        for t, start in [(t, 0) for t in readers] + [(comparer, reading)])
    differences = ''.join(
        f'<li><p>{prose(d["text"])}</p>' + ''.join(
            f'<div class="proof">{link("pull", e["pr"], tab="/files")}<div><small>{escape(e["file"])}</small><code>{escape(e["quote"].strip())}</code></div></div>'
            for e in d['evidence']) + '</li>' for d in c['differences'])
    readers_say = ''.join(
        f'<li>{link("pull", x["pr"])} {prose(x["summary"])}'
        + (f' <em>Not found in its diff: {prose("; ".join(x["not_covered"]))}</em>' if x['not_covered'] else '')
        + (f' <em>{x["left_out"]} file(s) were not read.</em>' if x['left_out'] else '') + '</li>' for x in c['readers'])
    dropped = c['claims']['total'] - c['claims']['kept']
    return f'''<article class="box run" id="compare-{int(c["issue"])}" data-text="{escape(f"#{c['issue']} {c['title']} {' '.join('#' + h for h in c['heads'])}".lower(), quote=True)}">
<header>{icon("hubot")}<div><h3>{link("issues", c["issue"], c["title"])}</h3><p class="by">Issue #{int(c["issue"])}, compared {escape(c["created"][:10])} by {escape(comparer["model"])}</p></div>
<span class="kind">{escape(c["relationship"].capitalize())}</span></header>
<div class="time"><ol class="bars">{bars}</ol><p>{icon("check-circle-fill", "ok")}{c["claims"]["kept"]} of {c["claims"]["total"]} claims kept{f". {dropped} dropped because the quote was not in the diff" if dropped else ""}
<button type="button" class="btn replay">{icon("sync")}Replay</button></p></div>
<div class="body"><p>{prose(c["overview"])}</p><h4>What each one does</h4><ul>{readers_say}</ul>
{f"<h4>Differences</h4><ul class='diffs'>{differences}</ul>" if differences else "<p>No difference between them could be proven from the diffs.</p>"}
<h4>Check before choosing</h4><ul>{"".join(f"<li>{prose(x)}</li>" for x in c["check_first"])}</ul></div></article>'''


def missing_basics(prs):
    listed = [(p, basics(p)) for p in prs]
    return [(p, b) for p, b in listed if any(missing for _, missing in b.values())]


def basics_table(listed):
    if not listed:
        return '<p class="empty">Every open pull request has the basics.</p>'
    head = ''.join(f'<th scope="col">{c}</th>' for c in listed[0][1])
    body = ''.join(
        f'<tr data-text="{search_text(p)}"><th scope="row">{link("pull", p["number"], p["title"])}<br><span>#{p["number"]} by {escape(login(p))}</span></th>'
        + ''.join(f'<td class="{"missing" if m else ""}">{escape(t)}</td>' for t, m in b.values()) + '</tr>'
        for p, b in listed)
    return ('<div class="scroll" tabindex="0" role="region" aria-label="Pull requests with missing basics">'
            f'<table class="basics"><thead><tr><th scope="col">Pull request</th>{head}</tr></thead><tbody>{body}</tbody></table></div>')


# ---------- results, shared by the page and the command line ----------

def analyse(prs, issues, now, daily=()):
    prs = sorted(prs, key=lambda p: p['createdAt'], reverse=True)
    people, bots = [p for p in prs if not is_bot(p)], [p for p in prs if is_bot(p)]
    lanes = {'maintainer': [], 'author': [], 'blocked': [], 'bots': [(p, next_actor(p)[1]) for p in bots]}
    for pr in people:
        who, why = next_actor(pr)
        lanes[who].append((pr, why))
    lanes['maintainer'].sort(key=lambda item: queue_key(item[0]))
    since = iso(now - timedelta(days=NEW_ISSUE_DAYS))
    recent = [i for i in issues if i['createdAt'] > since and i['state'] == 'OPEN']
    return {'open': len(prs), 'lanes': lanes, 'groups': competing(people), 'recent': recent,
            'similar': related(recent, issues), 'basics': missing_basics(people), 'daily': list(daily), 'comparisons': {}}


def pr_summary(pr, reasons=()):
    return {'number': pr['number'], 'title': pr['title'], 'url': url('pull', pr['number']), 'author': login(pr),
            'reasons': list(reasons), 'approvals': approvals(pr), 'additions': pr['additions'], 'deletions': pr['deletions'],
            'created': pr['createdAt'],
            'issues': [{'number': i['number'], 'url': url('issues', i['number']), 'verified': 'verified' in labels(i)}
                       for i in linked_issues(pr)]}


def summary(found, now):
    """The same results as the page, as plain data for queue.json."""
    return {
        'repository': FULL, 'updated': iso(now), 'open': found['open'],
        'lanes': {name: [pr_summary(p, why) for p, why in items] for name, items in found['lanes'].items()},
        'same_issue': [{'number': i['number'], 'title': i['title'], 'url': url('issues', i['number']),
                        'pull_requests': [pr_summary(p, next_actor(p)[1]) for p in members],
                        'merged': [url('pull', n) for n in merged]} for i, members, merged in found['groups']],
        'new_issues': [{'number': i['number'], 'title': i['title'], 'url': url('issues', i['number']), 'author': login(i),
                        'verified': 'verified' in labels(i), 'facts': issue_facts(i),
                        'pull_requests': [{'url': url('pull', p['number']), 'state': p['state'].lower()}
                                          for p in i['closedByPullRequestsReferences']['nodes']],
                        'possibly_related': [{'number': o['number'], 'title': o['title'], 'url': url('issues', o['number']),
                                              'state': o['state'].lower()} for _, o in found['similar'][i['number']]]}
                       for i in found['recent']],
        'comparisons': list(found['comparisons'].values()),
        'missing_basics': [{**pr_summary(p), 'missing': {k: t for k, (t, m) in b.items() if m}} for p, b in found['basics']],
    }


def page_data(found, now, build):
    """What the page's script needs: one entry per open pull request, and the daily counts."""
    return {
        'repo': FULL, 'updated': iso(now), 'build': build,
        'daily': [{'day': d, 'opened': o, 'merged': m} for d, o, m in found['daily']],
        'prs': [{'n': p['number'], 'title': p['title'], 'author': login(p), 'lane': lane, 'approvals': min(approvals(p), APPROVALS_NEEDED),
                 'lines': p['additions'] + p['deletions'], 'created': p['createdAt']}
                for lane, items in found['lanes'].items() for p, _ in items]}


def render(found, now, build=None):
    web = HERE / 'web'
    lanes = found['lanes']
    count = {name: len(items) for name, items in lanes.items()}
    font = base64.b64encode((HERE / 'fonts' / 'mona-sans.woff2').read_bytes()).decode()
    template = (web / 'template.html').read_text()
    for name, text in (('STYLE', (web / 'app.css').read_text()), ('FONT', font), ('SCRIPT', (web / 'app.js').read_text())):
        template = template.replace('{{' + name + '}}', text)
    template = re.sub(r'\{\{icon:([\w-]+)\}\}', lambda m: icon(m[1]), template)

    def digests(tag):
        return ' '.join("'sha256-" + base64.b64encode(hashlib.sha256(code.encode()).digest()).decode() + "'"
                        for code in re.findall(rf'<{tag}>(.*?)</{tag}>', template, re.S))

    build = build or {'seconds': 0, 'requests': 0}
    recent = ''.join(issue_row(i, found['similar'][i['number']], now) for i in found['recent'])
    runs = found['comparisons']
    # "<" is escaped so a title can't close the script element early.
    data = json.dumps(page_data(found, now, build)).replace('<', '\\u003c')
    values = {
        'CSP': f"default-src 'none'; style-src {digests('style')}; style-src-attr 'unsafe-inline'; font-src data:; img-src data:; "
               f"script-src {digests('script')}; connect-src 'self' https://api.github.com; base-uri 'none'; form-action 'none'",
        'REPO': escape(FULL), 'HOME': escape(HOME), 'UPDATED': iso(now), 'UPDATED_TEXT': now.strftime('%d %b, %H:%M UTC'),
        'DATA': data, 'OPEN': str(found['open']),
        **{f'N_{name.upper()}': str(n) for name, n in count.items()},
        **{name.upper(): rows(items, now, name) for name, items in lanes.items()},
        'N_COMPETING': str(len(found['groups'])),
        'COMPETING': ''.join(group_html(g, now, runs) for g in found['groups']) or '<p class="empty">No open pull requests share an issue.</p>',
        'N_ISSUES': str(len(found['recent'])), 'DAYS': str(NEW_ISSUE_DAYS), 'HISTORY': str(HISTORY_DAYS),
        'ISSUES': f'<ul class="rows">{recent}</ul>' if recent else '<p class="empty">No new issues.</p>',
        'N_BASICS': str(len(found['basics'])), 'BASICS': basics_table(found['basics']),
        'N_RUNS': str(len(runs)),
        'RUNS': ''.join(comparison_html(c) for c in runs.values()) or '<p class="empty">No saved comparison matches the current commits. Run <code>review-queue compare ISSUE --run --save</code> to make one.</p>',
        'BUILD_SECONDS': f'{build["seconds"]:.0f}', 'BUILD_REQUESTS': str(build['requests']),
        'CLAIMS_KEPT': str(sum(c['claims']['kept'] for c in runs.values())), 'CLAIMS_TOTAL': str(sum(c['claims']['total'] for c in runs.values())),
        'AGENT_CALLS': str(sum(len(c['trace']) for c in runs.values())),
    }
    # One pass, so text from GitHub that looks like a placeholder is never expanded.
    return re.sub(r'\{\{(\w+)\}\}', lambda m: values[m[1]], template)


def main():
    import review_queue_ai   # only reads saved comparisons here; building the page never calls a model
    now, started = datetime.now(timezone.utc), time.monotonic()
    try:
        prs, issues, daily = fetch(now)
    except RuntimeError as error:
        sys.exit(f'{error}\nKept the previous page.')
    build = {'seconds': time.monotonic() - started, 'requests': len(REQUESTS)}
    found = analyse(prs, issues, now, daily)
    found['comparisons'] = review_queue_ai.load_current(found['groups'])
    files = {OUT: render(found, now, build), OUT.with_name('queue.json'): json.dumps(summary(found, now))}
    OUT.parent.mkdir(exist_ok=True)
    for path, content in files.items():
        fresh = path.with_suffix('.tmp')
        fresh.write_text(content)
        os.replace(fresh, path)
    print(f'{found["open"]} open PRs. Wrote {OUT} and queue.json')


if __name__ == '__main__':
    main()
