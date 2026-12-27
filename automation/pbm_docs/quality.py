"""PBM first-draft review rubric and offline pilot scoring."""

import json
import posixpath
import re
import sys
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

TECHNICAL_TARGET = 95
EDITORIAL_TARGET = 80
PILOT_SIZE = 20
EDITORIAL_CHECKS = {
    'task_clarity': 'States the user task, prerequisites, and expected result',
    'structure': 'Uses the right page, heading hierarchy, and sequence',
    'style': 'Follows Percona terminology and writing conventions',
    'examples': 'Provides usable commands or examples where needed',
    'links': 'Uses working, descriptive links and cross-references',
}


def quality_score(records):
    """Score human review records in delivery order, one initial draft per ticket."""
    if not isinstance(records, list):
        raise ValueError('Supply an array of first-draft review records.')
    rows = []
    tickets = set()
    for record in records[:PILOT_SIZE]:
        if not isinstance(record, dict):
            raise ValueError('Each review record must be an object.')
        ticket, sha = record.get('ticket', ''), record.get('draft_sha', '')
        if (not isinstance(ticket, str) or not re.fullmatch(r'PBM-[0-9]+', ticket)
                or not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha)):
            raise ValueError('Each review requires a PBM ticket and the full first-draft commit SHA.')
        if ticket in tickets:
            raise ValueError('Include each PBM ticket once. Score the original draft only.')
        tickets.add(ticket)
        technical, editorial = record.get('technical'), record.get('editorial')
        critical = record.get('critical_failure')
        if technical is not None and (
                not isinstance(technical, list)
                or any(not isinstance(x, str) or x not in ('pass', 'fail', 'unknown') for x in technical)
                or type(critical) is not bool):
            raise ValueError('Technical review requires pass/fail/unknown items and a Boolean critical_failure.')
        if editorial is not None and (
                not isinstance(editorial, dict) or set(editorial) != set(EDITORIAL_CHECKS)
                or any(type(x) is not bool for x in editorial.values())):
            raise ValueError('Editorial review requires a Boolean result for each of the five criteria.')
        correct = technical.count('pass') if technical else 0
        editorial_passes = sum(editorial.values()) if editorial is not None else None
        complete = bool(technical) and editorial is not None
        meets_targets = (complete and not critical and correct * 100 >= TECHNICAL_TARGET * len(technical)
                         and editorial_passes * 100 >= EDITORIAL_TARGET * len(EDITORIAL_CHECKS))
        # Use integer comparisons for the gate, so display rounding cannot turn a miss into a pass.
        rows.append({
            'ticket': ticket, 'draft_sha': sha,
            'technical_checks_passed': correct if technical else None,
            'technical_checks_total': len(technical) if technical else None,
            'technical_percent': round(100 * correct / len(technical), 2) if technical else None,
            'editorial_checks_passed': editorial_passes,
            'editorial_percent': (100 * editorial_passes // len(EDITORIAL_CHECKS)
                                  if editorial_passes is not None else None),
            'critical_failure': critical if technical is not None else None,
            'result': 'pass' if meets_targets else 'below_target' if complete else 'pending',
        })
    return {'pilot_size': PILOT_SIZE, 'cohort_size': len(rows),
            'meets_both_targets': sum(row['result'] == 'pass' for row in rows),
            'pending': sum(row['result'] == 'pending' for row in rows), 'drafts': rows}


class RenderedPage(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = set()
        self.anchors = set()
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get('id'):
            self.anchors.add(attributes['id'])
        if tag == 'a':
            if attributes.get('name'):
                self.anchors.add(attributes['name'])
            if attributes.get('href'):
                self.links.add(attributes['href'])


def broken_rendered_links(site):
    """Find broken relative links and anchors without contacting external hosts."""
    pages = {path.relative_to(site).as_posix(): RenderedPage(path.read_text(encoding='utf-8'))
             for path in site.rglob('*.html') if path.is_file() and not path.is_symlink()}
    defects = set()
    for path, page in pages.items():
        for href in page.links:
            try:
                parsed = urlsplit(href)
            except ValueError:
                continue
            if parsed.scheme or parsed.netloc or parsed.path.startswith('/'):
                continue
            target = (posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(parsed.path)))
                      if parsed.path else path)
            if target == '..' or target.startswith('../'):
                continue
            if (site / target).is_dir():
                target = posixpath.join(target, 'index.html').removeprefix('./')
            anchor = unquote(parsed.fragment).split(':~:text=', 1)[0]
            if (not (site / target).is_file()
                    or (anchor and target in pages and anchor not in pages[target].anchors)):
                defects.add((path, target, anchor))
    return defects


if __name__ == '__main__':
    try:
        print(json.dumps(quality_score(json.load(sys.stdin)), indent=2))
    except ValueError as exc:
        sys.exit(str(exc))
