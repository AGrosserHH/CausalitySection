"""Does the treatment lower the event in part of the data?

Single values of PN, PS and PNS assume that the treatment never prevents the event for anyone. The
average can be positive and the assumption still wrong: more events among younger people, fewer among
older ones. If the treatment lowers the share with the event in a subgroup, it prevents the event for
somebody there. The reverse does not follow: no such subgroup does not mean that nobody is protected.

The subgroups are fixed before the result is known: the reader names adjustment variables in the
specification, and each category is a subgroup, or each half of a numeric variable. The intervals are
widened for the number of subgroups (Bonferroni), so that looking at many of them does not find a
contradiction by chance.

No Django, network, files or provider calls.
"""
from __future__ import annotations

from dataclasses import replace

import numpy as np

MAX_SUBGROUPS = 20
# With few cases, none at all among 20 treated observations looks like a certain effect and is chance.
# Required: if the treatment had no effect, the smaller group would be expected to have this many events,
# and as many observations without it. Simulated without any effect, 7 subgroups: at least one false
# alarm in up to 72% of the datasets without this rule; with it 1% on average and 3-7% at worst.
MINIMUM_EXPECTED = 10
FAILURES = (ValueError, ZeroDivisionError, FloatingPointError, np.linalg.LinAlgError)  # AnalysisError is a ValueError


def _numbers(values, name_the_rows):
    """The values with four decimals, or with as many as it takes for the labels to name their rows.

    Rounded further, 0.00002 would read "0", and two close values the same.
    """
    for decimals in range(4, 20):
        texts = [np.format_float_positional(value, precision=decimals, trim='-') for value in values]
        texts = ['0' if float(text) == 0 else text for text in texts]  # not "-0"
        if name_the_rows([float(text) for text in texts]):
            return texts
    return [np.format_float_positional(value, trim='-') for value in values]


def defined_subgroups(d):
    """(variable, label, rows) of every subgroup, from the prepared columns alone. No outcome is looked at."""
    groups = []
    for name in d.spec['subgroups']:
        columns = [i for i, owner in enumerate(d.owners) if owner == name]
        coding = next(item for item in d.encoding if item['variable'] == name)
        if coding['kind'] == 'numeric':
            values = d.x[:, columns[0]]
            distinct = np.unique(values)
            middle = float(np.median(values))
            if len(distinct) == 2:
                shown = _numbers(distinct, lambda shown: shown[0] != shown[1])
                groups += [(name, f'{name} = {text}', values == value) for value, text in zip(distinct, shown)]
            elif middle == distinct[-1]:
                shown, = _numbers([middle], lambda shown: np.array_equal(values < shown[0], values < middle))
                groups += [(name, f'{name} below {shown}', values < middle), (name, f'{name} = {shown}', values == middle)]
            else:
                shown, = _numbers([middle], lambda shown: np.array_equal(values <= shown[0], values <= middle))
                # More than half of the rows can share the lowest value: "up to" it would suggest lower ones.
                first = '=' if middle == distinct[0] else 'up to'
                groups += [(name, f'{name} {first} {shown}', values <= middle), (name, f'{name} above {shown}', values > middle)]
        else:
            others = [level for level in coding['categories'] if level != coding['reference']]
            rows = {level: d.x[:, column] == 1 for level, column in zip(others, columns)}
            rows[coding['reference']] = (d.x[:, columns] == 0).all(axis=1)
            groups += [(name, f'{name} = {level}', rows[level]) for level in coding['categories']]
    return groups


def part(d, rows):
    """The prepared comparison on some of its rows. Columns without variation there are left out."""
    x = d.x[rows]
    varies = np.ptp(x, axis=0) > 0 if len(x) else np.zeros(d.x.shape[1], bool)
    return replace(d, t=d.t[rows], y=d.y[rows], x=x[:, varies], target=np.ones(int(rows.sum()), bool),
                   labels=[v for v, keep in zip(d.labels, varies) if keep], owners=[v for v, keep in zip(d.owners, varies) if keep])


def _too_small(d):
    if not len(d.t):
        return 'No observation.'
    smaller = min(d.t.sum(), len(d.t) - d.t.sum())
    events = d.y.mean()
    expected = smaller * min(events, 1 - events)
    if expected >= MINIMUM_EXPECTED:
        return ''
    kind = 'with' if events <= .5 else 'without'
    about = f'{expected:.0f}'
    if int(about) >= MINIMUM_EXPECTED:
        about = f'{np.floor(expected * 10) / 10:.1f}'  # 9.75 is not "about 10" where at least 10 are needed
    return (f'Too few cases to tell an effect from chance: the smaller group has {int(smaller)} observations, and about {about} '
            f'of them would be expected {kind} the event if the treatment changed nothing. At least {MINIMUM_EXPECTED} are needed.')


def subgroup_check(d, effect_and_interval, event):
    """The effect in every selected subgroup and what it says about the assumption; None if none is selected.

    `effect_and_interval(d, confidence)` is the engine's estimate: (effect, (lower, upper) or None, reason).
    """
    if not d.spec.get('subgroups'):
        return None
    groups = defined_subgroups(d)
    result = {'variables': list(d.spec['subgroups']), 'level': d.spec['confidence'], 'subgroups': []}
    if len(groups) > MAX_SUBGROUPS:
        return {**result, 'status': 'not_assessed',
                'summary': f'The selected variables form {len(groups)} subgroups; at most {MAX_SUBGROUPS} can be checked. Select fewer variables.'}
    # Wider for every subgroup, whether it can be assessed or not: the number is fixed before any estimate.
    confidence = 1 - (1 - d.spec['confidence']) / len(groups)
    for variable, label, rows in groups:
        sub = part(d, rows)
        row = {'variable': variable, 'label': label, 'observations': int(rows.sum()), 'treated': int(sub.t.sum()),
               'effect': None, 'interval': None, 'reading': 'not_assessed', 'note': _too_small(sub)}
        result['subgroups'].append(row)
        if row['note']:
            continue
        try:
            effect, interval, reason = effect_and_interval(sub, confidence)
        except FAILURES as exc:
            row['note'] = str(exc) or 'The effect could not be estimated in this subgroup.'
            continue
        row.update(effect=float(effect), note=reason)
        if interval is not None:
            low, high = interval
            row.update(interval={'lower': float(low), 'upper': float(high)},
                       reading='contradicts' if high < 0 else 'lower_within_chance' if effect < 0 else 'not_lower')

    against = [row['label'] for row in result['subgroups'] if row['reading'] == 'contradicts']
    assessed = sum(row['reading'] != 'not_assessed' for row in result['subgroups'])
    missing = len(groups) - assessed
    if against:
        status = 'contradicted'
        summary = (f'The treatment lowers the share with {event} by more than chance explains in {len(against)} of {len(groups)} '
                   f'subgroups: {"; ".join(against)}. If graph and model are right, it prevents the event for some observations there.')
    elif assessed:
        status = 'not_contradicted'
        summary = (f'The treatment does not lower the share with {event} by more than chance explains in any of the {assessed} '
                   'assessed subgroups. This does not confirm the assumption: the treatment can still prevent the event for some '
                   'observations in each of them.')
    else:
        status, summary = 'not_assessed', 'No subgroup could be assessed.'
    if missing and assessed:
        summary += f' Not assessed: {missing} of {len(groups)} subgroups.'
    return {**result, 'status': status, 'summary': summary,
            'method': (f"The method of the comparison, fitted again in each subgroup. The {d.spec['confidence']:.0%} intervals are widened "
                       f'so that they hold for all {len(groups)} subgroups together (Bonferroni).')}
