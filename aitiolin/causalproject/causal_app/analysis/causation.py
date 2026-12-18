"""Was it the treatment? Probabilities of necessity (PN) and sufficiency (PS), and of both (PNS).

An average effect says how many more events the treatment leads to. It does not say whether the
observations that have the event with the treatment are the ones that would not have it without:
nobody is observed under both. The data therefore give a range for each quantity, the bounds of
Tian and Pearl (2000). They become one number only under the assumption that the treatment never
prevents the event for anyone (monotonicity), and that number is the lower end of the range.

Everything follows from four shares with the event: the observed one of either group, and the one
the group would have had under the other treatment, as the comparison's own method estimates it.

No Django, network, files or provider calls.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .subgroups import subgroup_check

REFERENCE = 'Tian and Pearl (2000), Probabilities of causation: bounds and identification'
# Every bootstrap sample fits the model again; same limits as the weighting bootstrap of the effect.
BOOTSTRAP_ROW_LIMIT = 10000
MINIMUM_SUCCESS_SHARE = 0.9
MINIMUM_SAMPLES = 40
SMALL_GROUP = 10
# The unobserved share is learned from the other group. With few of the cases it depends on there, the
# bootstrap interval is too narrow: simulated with weighting, the 95% interval of PN held the truth in 88%
# of the datasets with about 4 events among the controls, 91% with 10 and 93% with 18 (CoverageTests).
# The same at the other end of the scale: with about 3 controls without the event it held the true range of
# PN in 87% of the datasets and that of PNS in 92%, with about 10 in 91% and 93%.
# Linear regression with adjustment variables keeps its interval even without any such case, because its
# samples still differ (_doubts). Simulated with 300 rows and a linear model that is right: the interval of
# PN held the true range in 110 of 112 datasets without a control that has the event where 1% of the
# controls have it, and in 25 of 58 where 2.6% do and none among 150 controls is a rare accident.
FEW_IN_OTHER_GROUP = 20
TOLERANCE = 1e-9
FAILURES = (ValueError, ZeroDivisionError, FloatingPointError, np.linalg.LinAlgError)  # AnalysisError is a ValueError


@dataclass
class Shares:
    """Shares with the event, between 0 and 1."""
    treated: float          # observed, treated
    treated_without: float  # the same observations without the treatment, estimated
    control: float          # observed, controls
    control_with: float     # the same observations with the treatment, estimated
    treated_rows: float     # share of the observations that are treated


def applies(spec):
    """Two treatment values, an event that happens or not, and a comparison that claims an effect."""
    return (spec['treatment_kind'] == 'categorical' and spec['outcome_kind'] == 'binary'
            and spec['method'] != 'descriptive_difference')


def ranges(shares):
    """Lowest and highest value of PN, PS and PNS that fit the shares; None where no case exists."""
    r1, c1, r0, c0 = shares.treated, shares.treated_without, shares.control, shares.control_with
    # Within the treated: the share that has the event with the treatment and not without it.
    needed = max(0.0, r1 - c1), min(r1, 1 - c1)
    # Within the controls: the share that would have it with the treatment and does not without it.
    produced = max(0.0, c0 - r0), min(1 - r0, c0)
    weight = shares.treated_rows
    return {'PN': tuple(v / r1 for v in needed) if r1 > 0 else None,
            'PS': tuple(v / (1 - r0) for v in produced) if r0 < 1 else None,
            'PNS': tuple(weight * a + (1 - weight) * b for a, b in zip(needed, produced))}


def observed_and_estimated(d, counterfactual):
    """The four shares for prepared rows. `counterfactual` is the engine's estimate of the two unobserved ones."""
    treated = d.t == 1
    without, with_ = counterfactual(d)
    return Shares(float(d.y[treated].mean()), float(without), float(d.y[~treated].mean()), float(with_), float(treated.mean()))


def _limited(shares):
    return replace(shares, treated_without=float(np.clip(shares.treated_without, 0, 1)),
                   control_with=float(np.clip(shares.control_with, 0, 1)))


def method_ranges(d, counterfactual):
    """The three ranges under one method, to compare methods; None where that method gives none."""
    try:
        shares = observed_and_estimated(d, counterfactual)
    except FAILURES:
        return None
    if not _possible(shares):
        return None
    return {name: None if limits is None else list(limits) for name, limits in ranges(_limited(shares)).items()}


def _possible(shares):
    values = [shares.treated_without, shares.control_with]
    return bool(np.isfinite(values).all() and min(values) >= -TOLERANCE and max(values) <= 1 + TOLERANCE)


def _unavailable(reason):
    return {'status': 'unavailable', 'reason': reason}


def _intervals(d, counterfactual, single):
    """Percentile bootstrap: for a range from its lower to its upper end, for a single value around it."""
    spec = d.spec
    if spec['uncertainty'] == 'none':
        return _unavailable('Not requested.'), {}, set()
    if spec['method'] == 'propensity_score_matching':
        return _unavailable('An ordinary bootstrap is not valid for matching, so none is substituted.'), {}, set()
    if len(d.t) > BOOTSTRAP_ROW_LIMIT:
        return _unavailable(f'The full-refit bootstrap is limited to {BOOTSTRAP_ROW_LIMIT:,} observations.'), {}, set()
    rng = np.random.default_rng([spec['seed'], 4])
    samples = {'PN': [], 'PS': [], 'PNS': []}
    rejected = {'failed_fits': 0, 'impossible_shares': 0}
    for _ in range(spec['bootstrap_reps']):
        rows = rng.integers(0, len(d.t), len(d.t))
        t = d.t[rows]
        try:
            if t.min() == t.max():
                raise ValueError('Only one group in this sample.')
            shares = observed_and_estimated(replace(d, t=t, y=d.y[rows], x=d.x[rows]), counterfactual)
            if not np.isfinite([shares.treated_without, shares.control_with]).all():
                raise ValueError('No finite share in this sample.')
        except FAILURES:
            rejected['failed_fits'] += 1
            continue
        # The rule of the estimate itself: a share outside 0-100% is not cut off and used.
        if not _possible(shares):
            rejected['impossible_shares'] += 1
            continue
        for name, limits in ranges(_limited(shares)).items():
            if limits is not None:
                samples[name].append(limits)
    needed = max(MINIMUM_SAMPLES, MINIMUM_SUCCESS_SHARE * spec['bootstrap_reps'])
    tail = (1 - spec['confidence']) / 2
    result, still = {}, set()
    for name, values in samples.items():
        if len(values) >= needed:
            values = np.array(values)
            result[name] = {'lower': float(np.quantile(values[:, 0], tail)),
                            'upper': float(np.quantile(values[:, 0 if single else 1], 1 - tail))}
            # Every sample with the same answer: such an interval has no width, whatever the uncertainty is.
            if np.ptp(values[:, :1] if single else values, axis=0).max() <= TOLERANCE:
                still.add(name)
    counts = {'requested_replicates': spec['bootstrap_reps'], 'successful_replicates': len(samples['PNS']),
              # PN needs treated rows with the event and PS controls without it; a sample can have none.
              'successful_replicates_by_quantity': {name: len(values) for name, values in samples.items()},
              'rejected_replicates': rejected}
    if not result:
        if rejected['impossible_shares'] > rejected['failed_fits']:
            reason = (f"In {rejected['impossible_shares']} of {spec['bootstrap_reps']} bootstrap samples the model put a share outside "
                      '0–100%, and too few samples are left. Choose logistic outcome regression or weighting.')
        else:
            reason = 'Too many bootstrap refits failed; no partial interval is presented.'
        return {**_unavailable(reason), **counts}, {}, set()
    return {'status': 'available', 'level': spec['confidence'], **counts, 'seed': spec['seed'],
            'method': ('Percentile bootstrap, the model refitted in every replicate; '
                       + ('around the single value' if single else 'from the lower to the upper end of the range')),
            'scope': 'Independent observations; excludes graph and unmeasured-confounding uncertainty.'}, result, still


def _cases(d, event):
    """How many controls (0) and treated observations (1) have the event (1) or not (0), with the words for them."""
    cases = {}
    for treated, group in enumerate(('control', 'treated observation')):
        for has in (1, 0):
            count = int(((d.t == treated) & (d.y == has)).sum())
            cases[treated, has] = count, f"{group}{'' if count == 1 else 's'} {'with' if has else 'without'} {event}"
    return cases


def _doubts(cases, spread, still):
    """Sentences on intervals that few cases make too narrow. Removes from `spread` the ones no sample can vary.

    What a group would have had under the other treatment is learned from the other group: PN rests on
    the outcomes of the controls, PS on those of the treated. If all of them are the same, weighting and
    logistic regression repeat the same share in every bootstrap sample, and the interval would have no
    width however few rows there are. PNS adds both parts and is fixed where both are: every control has
    the event, no treated observation has it, or the two groups have nothing in common.

    Linear regression with adjustment variables draws one line through both groups, so its samples still
    differ. `still` names the quantities whose samples all agree; another one keeps its interval, with the
    note that it may be too narrow.
    """
    empty = {key: [] if count else [text] for key, (count, text) in cases.items()}
    fixed = {'PN': empty[0, 1] + empty[0, 0], 'PS': empty[1, 1] + empty[1, 0],
             'PNS': empty[0, 0] or empty[1, 1] or (empty[0, 1] + empty[1, 0] if empty[0, 1] and empty[1, 0] else [])}
    none, moving = {}, {}
    for name, missing in fixed.items():
        if missing and name in spread:
            (none if name in still else moving).setdefault(' and no '.join(missing), []).append(name)
            if name in still:
                del spread[name]
    doubts = [f"{' and '.join(names)} {'have' if len(names) > 1 else 'has'} no bootstrap interval: there are no {reason}, so the "
              f"samples cannot show how uncertain {'they are' if len(names) > 1 else 'it is'}."
              for reason, names in none.items()]
    doubts += [f"The bootstrap interval{'s' if len(names) > 1 else ''} of {' and '.join(names)} may be too narrow: there are no {reason}."
               for reason, names in moving.items()]
    # The cases an interval mostly moves with: for PNS the ones that limit its upper end.
    narrow = {}
    for name, few in (('PN', min(cases[0, 1], cases[0, 0])), ('PS', min(cases[1, 1], cases[1, 0])), ('PNS', min(cases[0, 0], cases[1, 1]))):
        if name in spread and few[0] < FEW_IN_OTHER_GROUP and not any(name in names for names in moving.values()):
            narrow.setdefault(few, []).append(name)
    for (count, text), names in narrow.items():
        doubts.append(f"The bootstrap interval{'s' if len(names) > 1 else ''} of {' and '.join(names)} may be too narrow: "
                      f"{'they depend' if len(names) > 1 else 'it depends'} on only {count} {text}.")
    return doubts


def _percent(value):
    return f'{value:.1%}'


def _span(low, high):
    return f'about {_percent(low)}' if _percent(low) == _percent(high) else f'between {_percent(low)} and {_percent(high)}'


def probabilities_of_causation(d, counterfactual, text, effect_and_interval=None):
    """PN, PS and PNS for one prepared comparison, with the sentences that say what they mean here.

    `text` turns a category value into the form the panel shows. `effect_and_interval` estimates the
    effect in a subgroup; without it the selected subgroups are not checked.
    """
    spec = d.spec
    if not applies(spec):
        return {'status': 'not_applicable',
                'reason': ('A descriptive difference makes no causal claim, so it cannot say what the treatment caused.'
                           if spec['method'] == 'descriptive_difference' else
                           'PN, PS and PNS need two treatment values and an outcome with two values.')}
    with_treatment = f"{spec['treatment']} = {text(spec['treatment_value'])}"
    without_treatment = f"{spec['treatment']} = {text(spec['control_value'])}"
    event = f"{spec['outcome']} = {text(spec['event_value'])}"
    try:
        shares = observed_and_estimated(d, counterfactual)
    except FAILURES as exc:
        return _unavailable(str(exc) or 'The shares without and with the treatment could not be estimated.')
    if not _possible(shares):
        return _unavailable(
            f'The model puts the share with {event} under the other treatment outside 0–100% '
            f'({_percent(shares.treated_without)} for the treated, {_percent(shares.control_with)} for the controls). '
            'Choose logistic outcome regression, weighting or matching.')
    shares = _limited(shares)
    limits = ranges(shares)
    assumed = bool(spec.get('monotonic_effect'))
    fits = shares.treated >= shares.treated_without - TOLERANCE and shares.control_with >= shares.control - TOLERANCE
    in_subgroups = subgroup_check(d, effect_and_interval, event) if effect_and_interval else None
    contradicted = bool(in_subgroups) and in_subgroups['status'] == 'contradicted'
    single = assumed and fits and not contradicted
    interval, spread, still = _intervals(d, counterfactual, single)
    doubts = []
    if spread:
        doubts += [f"{name} has no bootstrap interval: only {used} of {interval['requested_replicates']} samples contain such an "
                   'observation and could be used.'
                   for name, used in interval['successful_replicates_by_quantity'].items()
                   if name not in spread and limits[name] is not None]
        if spec['method'] == 'logistic_regression':
            # Its fit stops a hair short of 0 or 100%, so its samples differ in the last digits.
            still = set(spread)
        doubts += _doubts(_cases(d, event), spread, still)
        if not spread:
            interval = {**_unavailable('Within a group every observation has the same outcome, so the samples cannot show how '
                                       'uncertain these numbers are.'),
                        **{name: interval[name] for name in ('requested_replicates', 'successful_replicates',
                                                             'successful_replicates_by_quantity', 'rejected_replicates')}}

    had_event = int(((d.t == 1) & (d.y == 1)).sum())
    no_event = int(((d.t == 0) & (d.y == 0)).sum())
    definitions = (
        ('PN', 'Probability of necessity', had_event,
         f'Of the {had_event:,} observations with {with_treatment} and {event}: what share would not have had {event} '
         f'under {without_treatment}?'),
        ('PS', 'Probability of sufficiency', no_event,
         f'Of the {no_event:,} observations with {without_treatment} and without {event}: what share would have had '
         f'{event} under {with_treatment}?'),
        ('PNS', 'Probability of necessity and sufficiency', len(d.t),
         f'Of all {len(d.t):,} observations: what share would have {event} under {with_treatment}, but not under '
         f'{without_treatment}?'),
    )
    quantities = []
    for name, label, count, question in definitions:
        item = {'id': name, 'label': label, 'question': question, 'observations': count, 'status': 'available',
                'lower': None, 'upper': None, 'value': None, 'interval': spread.get(name)}
        if limits[name] is None:
            item.update(status='unavailable', answer='No such observation in this comparison.')
        else:
            low, high = limits[name]
            item.update(lower=float(low), upper=float(high), value=float(low) if single else None)
            item['answer'] = (f'{_percent(low)} under the assumption; {_span(low, high)} without it.' if single
                              else f'{_span(low, high)}.'.capitalize())
        quantities.append(item)

    notes = []
    if assumed and not fits:
        notes.append(
            f'You assumed that the treatment never prevents {event}, but the method estimates a lower share with {event} '
            'under the treatment in at least one group. The two do not go together, so no single values are given.')
    elif assumed and contradicted:
        notes.append(
            f'You assumed that the treatment never prevents {event}, but it lowers the share with {event} in at least one of your '
            'subgroups. The two do not go together, so no single values are given.')
    if shares.treated < shares.treated_without and shares.control_with < shares.control:
        notes.append(
            f'The treatment lowers the share with {event} here, so the lower ends are 0%. To ask what the treatment '
            'prevents, select the other outcome value as the event.')
    notes.extend(doubts)
    for group, count in (('PN', had_event), ('PS', no_event)):
        if 0 < count < SMALL_GROUP:
            notes.append(f'{group} rests on only {count} observation{"s" if count != 1 else ""}.')
    return {
        'status': 'available', 'reason': '', 'monotonic_effect_assumed': assumed, 'single_values': single,
        'quantities': quantities, 'interval': interval, 'subgroup_check': in_subgroups,
        'shares': {'treated_observed': shares.treated, 'treated_without_treatment': shares.treated_without,
                   'control_observed': shares.control, 'control_with_treatment': shares.control_with,
                   'treated_fraction': shares.treated_rows},
        'basis': (
            f'With {with_treatment}, {_percent(shares.treated)} had {event}; under {without_treatment} an estimated '
            f'{_percent(shares.treated_without)} of the same observations would have had it. With {without_treatment}, '
            f'{_percent(shares.control)} had it; under {with_treatment} an estimated {_percent(shares.control_with)} '
            'of them would have.'),
        'notes': notes, 'reference': REFERENCE}
