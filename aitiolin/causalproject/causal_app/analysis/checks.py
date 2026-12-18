"""Checks that refer to one reviewed comparison.

Every check repeats the comparison's own calculation on the comparison's own prepared rows:
the same two treatment values, the same coding, the same target population and the same
adjustment variables. Nothing is read or coded a second time, so a check cannot quietly
answer a different question from the estimate it belongs to.

No Django, network, files or provider calls. The checks probe how stable the calculation is
on these data. None of them can show that the graph is right or that no unmeasured
confounder exists.
"""
from __future__ import annotations

from dataclasses import replace
import warnings

import numpy as np
import statsmodels.api as sm

from .causation import applies as causation_applies, method_ranges
from .engine import (
    METHODS, AnalysisError, counterfactual_shares, identify, point_estimate, prepare, standardized, target_rows, validate_spec,
)

CHECKS_SCHEMA = 'aitiolin.p1.checks.v1'
# Adjusted estimates that differ by more than this share of the largest one are flagged, and
# so is an estimate that a variable of pure noise moves by more than this share of its size.
# A judgement call, stated in the messages themselves.
AGREEMENT_LIMIT = 0.15
# A share says little about an estimate near zero: 0.000001 against 0.000002 is 50% apart.
# A difference is therefore flagged only when it is also larger than one standard error of
# the estimate, the precision with which the effect itself is known. One, not the two of a
# 95% interval: estimators run on the same rows share their sampling error, so they can
# differ by less than an interval and still answer differently. Also a judgement call.
# Above this t^2/df the linear regression fits the rows almost exactly (partial R2 > 0.999999).
NEAR_EXACT_FIT = 1e6
PLACEBO_REPETITIONS = 100
PLACEBO_LEVEL = 0.05
STABILITY_REPETITIONS = 20
SUBSAMPLE_FRACTION = 0.8
# Every repetition fits the model again; same limit as the weighting bootstrap.
SIMULATION_ROW_LIMIT = 10000
# Like the bootstrap: no verdict from a set of repetitions of which many failed.
MINIMUM_SUCCESS_SHARE = 0.9
CONFOUNDER_STRENGTHS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.3)
REGRESSIONS = ('linear_regression', 'logistic_regression')
NOTE = ('These checks probe how stable the calculation is on these data. None of them can show that the graph '
        'is right or that no unmeasured confounder exists.')


# Estimators can fail in ways the engine does not name; none of them may take the other checks down.
FAILURES = (ValueError, ZeroDivisionError, FloatingPointError, np.linalg.LinAlgError)  # AnalysisError is a ValueError


def _number(value):
    """About four significant digits with a sign, and no exponent notation for ordinary sizes."""
    size = abs(value)
    if size == 0:
        return '0'
    if size < 1e-4 or size >= 1e15:
        return f'{value:+.3g}'
    decimals = min(6, max(0, 3 - int(np.floor(np.log10(size)))))
    return f'{value:+,.{decimals}f}'


def _wording(spec):
    """Two formatters, for one effect and for a range, in the units the comparison itself uses."""
    if spec['outcome_kind'] == 'binary':
        return (lambda value: f'{value * 100:+.2f} percentage points',
                lambda low, high: f'from {low * 100:+.2f} to {high * 100:+.2f} percentage points')
    unit = spec['units']
    return (lambda value: f'{_number(value)} {unit}',
            lambda low, high: f'from {_number(low)} to {_number(high)} {unit}')


def _size(spec):
    """A formatter for the size of a difference: no sign, in the units of the comparison."""
    if spec['outcome_kind'] == 'binary':
        return lambda value: f'{abs(value) * 100:.2f} percentage points'
    return lambda value: f'{_number(abs(value)).lstrip("+")} {spec["units"]}'


def _linear_fit(d):
    """Ordinary least squares of the outcome on the treatment and the adjustment variables.

    Returns the estimate for the comparison's contrast, its classical standard error and the
    residual degrees of freedom, or None where the regression cannot be fitted.
    """
    rows = len(d.t)
    spec = d.spec
    treatment, step = d.t, 1.0
    if spec['treatment_kind'] != 'categorical':
        # The dose in the units of the engine's own regression: the estimate does not depend on them, the arithmetic does.
        spread = float(d.t.std())
        if not spread > 1e-12 * np.abs(d.t).max():
            return None
        treatment, step = (d.t - d.t.mean()) / spread, float(spec['treatment_value'] - spec['control_value']) / spread
    design = np.column_stack([np.ones(rows), treatment, standardized(d.x)])
    if rows <= design.shape[1] + 5 or np.linalg.matrix_rank(design) < design.shape[1]:
        return None
    fit = sm.OLS(d.y, design).fit()
    estimate, standard_error = float(fit.params[1] * step), float(fit.bse[1] * abs(step))
    freedom = float(fit.df_resid)
    if not np.isfinite([estimate, standard_error]).all() or standard_error <= 0 or freedom <= 0:
        return None
    return estimate, standard_error, freedom


def _margin(d, recorded=None):
    """One standard error of the estimate: the size below which a difference is not flagged.

    The standard error the comparison recorded for itself. Where it recorded none (matching
    has no interval, and an interval can be switched off), the classical standard error of
    the linear outcome regression on the same rows. None where neither exists.
    """
    interval = (recorded or {}).get('confidence_interval') or {}
    error = interval.get('standard_error')
    if interval.get('status') == 'available' and isinstance(error, (int, float)) and np.isfinite(error) and error > 0:
        return {'value': float(error), 'source': 'recorded_interval', 'label': 'as recorded with the comparison'}
    fit = _linear_fit(d)
    if fit is None:
        return None
    return {'value': fit[1], 'source': 'linear_regression', 'label': 'from the linear outcome regression on the same rows'}


def _robustness_value(f_squared):
    """(sqrt(f^4 + 4 f^2) - f^2) / 2, written so that it survives a large f^2.

    As written in this line the two terms are nearly equal for a large f^2, and above about
    1e16 their difference is lost entirely: an almost exact fit reported 0% where the answer
    is 100%. Multiplying by the conjugate gives the same value without a subtraction.
    """
    if not f_squared > 0:
        return 0.0
    with np.errstate(over='ignore', divide='ignore'):
        return float(2.0 / (np.sqrt(1.0 + np.float64(4.0) / np.float64(f_squared)) + 1.0))


def _repeat(variants):
    """Estimate every variant of the prepared rows. One that cannot be estimated is counted, not hidden."""
    values, failed = [], 0
    for variant in variants:
        try:
            value = point_estimate(variant)
        except FAILURES:
            value = None
        if value is None or not np.isfinite(value):
            failed += 1
        else:
            values.append(value)
    return np.array(values, float), failed


def _not_run(base, rows):
    return {**base, 'status': 'unavailable',
            'summary': (f'Not run: checks that fit the model again many times are limited to {SIMULATION_ROW_LIMIT:,} '
                        f'observations, and this comparison uses {rows:,}.')}


def _too_many_failures(base, repetitions, failed):
    return {**base, 'status': 'unavailable', 'repetitions': repetitions, 'successful': repetitions - failed,
            'summary': (f'Not assessed: {failed} of {repetitions} repetitions could not be estimated, '
                        'too many to draw a conclusion from the rest.')}


def estimator_agreement(d, baseline, margin=None):
    """The other estimators that fit this comparison, on the same rows and adjustment variables."""
    spec = d.spec
    show, span = _wording(spec)
    base = {'id': 'estimator_agreement', 'label': 'Other estimators',
            'question': 'Does the answer depend on the estimator?', 'limit': AGREEMENT_LIMIT,
            'detail': ('Every estimator uses the rows, treatment values, target population and adjustment variables of '
                       'the recorded comparison. Agreement does not show that the adjustment set is right: all of them '
                       'rely on it.')}
    methods = ['linear_regression']
    if spec['outcome_kind'] == 'binary':
        methods.append('logistic_regression')
    if spec['treatment_kind'] == 'categorical':
        methods += ['propensity_score_weighting', 'propensity_score_matching']
    estimates = []
    for method in methods:
        entry = {'method': method, 'label': METHODS[method], 'role': 'alternative', 'status': 'ok',
                 'estimated_effect': None, 'note': ''}
        variant = d
        if method == spec['method']:
            entry.update(role='recorded', estimated_effect=baseline)
        elif method == 'propensity_score_matching' and not d.x.shape[1]:
            entry.update(status='not_applicable', note='Matching needs at least one adjustment variable.')
        else:
            keeps_interactions = method in REGRESSIONS
            variant = replace(d, spec={**spec, 'method': method,
                                       'interactions': spec['interactions'] if keeps_interactions else []})
            if spec['interactions'] and not keeps_interactions:
                entry['note'] = 'Without the treatment interactions: this estimator does not model the outcome.'
            try:
                entry['estimated_effect'] = point_estimate(variant)
            except AnalysisError as exc:
                entry.update(status='error', note=str(exc))
            except FAILURES:
                entry.update(status='error', note='This estimator could not be computed on these rows.')
        if causation_applies(spec) and entry['status'] == 'ok':
            # PN, PS and PNS lean on the method more than the effect does. Not part of the verdict.
            entry['probabilities_of_causation'] = method_ranges(variant, counterfactual_shares)
        estimates.append(entry)

    # The unadjusted difference on the same rows, for scale only.
    try:
        if spec['treatment_kind'] == 'categorical':
            unadjusted = float(d.y[d.t == 1].mean() - d.y[d.t == 0].mean())
        else:
            unadjusted = point_estimate(replace(d, spec={**spec, 'method': 'linear_regression', 'interactions': []},
                                                x=np.empty((len(d.t), 0)), labels=[], owners=[]))
        reference = {'status': 'ok', 'estimated_effect': unadjusted,
                     'note': 'Shown for scale. It is not a causal estimate and not part of the agreement check.'}
    except FAILURES as exc:
        reference = {'status': 'error', 'estimated_effect': None,
                     'note': str(exc) if isinstance(exc, AnalysisError) else 'Could not be computed on these rows.'}
    estimates.append({'method': 'unadjusted', 'label': 'Unadjusted difference, same rows', 'role': 'reference', **reference})

    usable = [entry for entry in estimates if entry['role'] != 'reference' and entry['status'] == 'ok']
    failed = sum(1 for entry in estimates if entry['status'] == 'error' and entry['role'] != 'reference')
    trailer = f' {failed} estimator{"s" if failed != 1 else ""} could not be run; the table says why.' if failed else ''
    if len(usable) < 2:
        reason = ('Only one estimator fits this comparison' if len(methods) == 1
                  else 'No other estimator could be run on this comparison')
        return {**base, 'status': 'unavailable', 'estimates': estimates, 'spread': None, 'relative_spread': None,
                'summary': f'{reason}, so agreement between methods could not be checked.' + trailer}
    lowest = min(usable, key=lambda entry: entry['estimated_effect'])
    highest = max(usable, key=lambda entry: entry['estimated_effect'])
    low, high = lowest['estimated_effect'], highest['estimated_effect']
    largest = max(abs(low), abs(high))
    spread = float(high - low)
    relative = spread / largest if largest > 0 else 0.0
    size = _size(spec)
    within = relative > AGREEMENT_LIMIT and margin is not None and spread <= margin['value']
    uncertainty = {'margin': None if margin is None else float(margin['value']),
                   'margin_source': None if margin is None else margin['source'], 'within_margin': bool(within)}
    if within:
        status = 'no_flagged_problem'
        summary = (f'The {len(usable)} adjusted estimators differ by {relative:.0%} of the largest estimate '
                   f'({span(low, high)}), but that difference of {size(spread)} is smaller than one standard error '
                   f'of the estimate ({size(margin["value"])}, {margin["label"]}). It is not flagged: the '
                   'difference is small against the precision of the estimate itself.')
    elif relative > AGREEMENT_LIMIT:
        status = 'warning'
        summary = (f'The {len(usable)} adjusted estimators differ by {relative:.0%} of the largest estimate '
                   f'(more than {AGREEMENT_LIMIT:.0%}): from {show(low)} ({lowest["label"]}) to {show(high)} '
                   f'({highest["label"]}). The choice of method is moving the answer. Check overlap and balance, '
                   'and report the range, not one number.')
        if margin is not None:
            summary += (f' The difference of {size(spread)} is larger than one standard error of the estimate '
                        f'({size(margin["value"])}, {margin["label"]}).')
    else:
        status = 'no_flagged_problem'
        summary = (f'The {len(usable)} adjusted estimators that fit this comparison agree within {relative:.0%} of '
                   f'the largest estimate ({span(low, high)}).')
    return {**base, **uncertainty, 'status': status, 'estimates': estimates, 'spread': spread,
            'relative_spread': float(relative), 'summary': summary + trailer}


def placebo_treatment(d, baseline, rng):
    """Shuffle the treatment between the rows and estimate again: what the method returns by chance."""
    spec = d.spec
    show, span = _wording(spec)
    base = {'id': 'placebo_treatment', 'label': 'Shuffled treatment',
            'question': 'Does the estimate stand out from chance?',
            'detail': ('Shuffling breaks every link between the treatment and the other variables, so these runs show '
                       'what the method returns when there is nothing to find. The check says whether the estimate '
                       'stands out from that. It says nothing about confounding, and because a shuffled treatment is '
                       'unrelated to the adjustment variables its range can be narrower than the uncertainty of the '
                       'estimate: the interval of the comparison stays the measure of that.')}
    if len(d.t) > SIMULATION_ROW_LIMIT:
        return _not_run(base, len(d.t))

    def variants():
        for _ in range(PLACEBO_REPETITIONS):
            shuffled = rng.permutation(d.t)
            yield replace(d, t=shuffled, target=target_rows(shuffled, spec['estimand']))

    values, failed = _repeat(variants())
    if len(values) < MINIMUM_SUCCESS_SHARE * PLACEBO_REPETITIONS:
        return _too_many_failures(base, PLACEBO_REPETITIONS, failed)
    as_extreme = int((np.abs(values) >= abs(baseline) * (1 - 1e-12)).sum())
    p_value = (as_extreme + 1) / (len(values) + 1)
    low, high = (float(v) for v in np.quantile(values, [0.025, 0.975]))
    opening = (f'With the treatment values shuffled between the rows, the method came as far from zero as the '
               f'recorded estimate in {as_extreme} of {len(values)} runs')
    if p_value <= PLACEBO_LEVEL:
        status = 'no_flagged_problem'
        summary = f'{opening}. Of the shuffled runs, 95% range {span(low, high)}; recorded: {show(baseline)}.'
    else:
        status = 'warning'
        summary = (f'{opening}, so the recorded estimate ({show(baseline)}) does not stand out from what the method '
                   f'returns for a treatment unrelated to everything else (95% of shuffled runs: {span(low, high)}). '
                   'This can mean no effect, or too few observations to see one.')
    return {**base, 'status': status, 'summary': summary, 'repetitions': PLACEBO_REPETITIONS,
            'successful': int(len(values)), 'mean': float(values.mean()), 'lower': low, 'upper': high,
            'as_extreme': as_extreme, 'p_value': float(p_value), 'level': PLACEBO_LEVEL}


def random_covariate(d, baseline, rng, margin=None):
    """Adjust additionally for a variable of pure noise, which should change nothing."""
    spec = d.spec
    show, span = _wording(spec)
    base = {'id': 'random_covariate', 'label': 'Added noise variable',
            'question': 'Does a variable of pure noise move the estimate?', 'limit': AGREEMENT_LIMIT,
            'detail': ('The noise is independent of every variable, so adjusting for it should change nothing.'
                       + (' Matching picks other partners as soon as the score changes, so it reacts more than a '
                          'regression does.' if spec['method'] == 'propensity_score_matching' else ''))}
    if len(d.t) > SIMULATION_ROW_LIMIT:
        return _not_run(base, len(d.t))

    def variants():
        for _ in range(STABILITY_REPETITIONS):
            noise = rng.standard_normal(len(d.t))
            # An owner of None can never be named in the treatment interactions.
            yield replace(d, x=np.column_stack([d.x, noise]), labels=[*d.labels, 'noise'], owners=[*d.owners, None])

    values, failed = _repeat(variants())
    if len(values) < MINIMUM_SUCCESS_SHARE * STABILITY_REPETITIONS:
        return _too_many_failures(base, STABILITY_REPETITIONS, failed)
    low, high = float(values.min()), float(values.max())
    largest_change = float(np.abs(values - baseline).max())
    numbers = {'repetitions': STABILITY_REPETITIONS, 'successful': int(len(values)), 'minimum': low, 'maximum': high,
               'largest_change': largest_change, 'relative_change': None,
               'margin': None if margin is None else float(margin['value']),
               'margin_source': None if margin is None else margin['source'], 'within_margin': False}
    size = _size(spec)
    if baseline == 0:
        return {**base, **numbers, 'status': 'information',
                'summary': (f'The recorded estimate is exactly zero, so a change cannot be given as a share of it. '
                            f'With a noise variable added the estimate ranged {span(low, high)}.')}
    relative = largest_change / abs(baseline)
    numbers['relative_change'] = float(relative)
    if relative > AGREEMENT_LIMIT and margin is not None and largest_change <= margin['value']:
        numbers['within_margin'] = True
        return {**base, **numbers, 'status': 'no_flagged_problem',
                'summary': (f'Adjusting additionally for a variable of pure noise moved the estimate by up to '
                            f'{relative:.0%} of its size ({len(values)} draws, {span(low, high)}; recorded: '
                            f'{show(baseline)}), but the largest change of {size(largest_change)} is smaller than '
                            f'one standard error of the estimate ({size(margin["value"])}, {margin["label"]}). '
                            'It is not flagged: the change is small against the precision of the estimate itself.')}
    if relative > AGREEMENT_LIMIT:
        return {**base, **numbers, 'status': 'warning',
                'summary': (f'Adjusting additionally for a variable of pure noise moved the estimate by up to '
                            f'{relative:.0%} of its size (more than {AGREEMENT_LIMIT:.0%}; {len(values)} draws, '
                            f'{span(low, high)}; recorded: {show(baseline)}). An estimate that reacts to noise '
                            'depends heavily on the exact model.'
                            + ('' if margin is None else
                               f' The largest change of {size(largest_change)} is larger than one standard error '
                               f'of the estimate ({size(margin["value"])}, {margin["label"]}).'))}
    return {**base, **numbers, 'status': 'no_flagged_problem',
            'summary': (f'Adjusting additionally for a variable of pure noise moved the estimate by at most '
                        f'{relative:.1%} of its size ({len(values)} draws, {span(low, high)}).')}


def data_subsample(d, baseline, rng):
    """Estimate again on random subsets of the rows: does the direction hold?"""
    spec = d.spec
    show, span = _wording(spec)
    base = {'id': 'data_subsample', 'label': 'Random subsets of the rows',
            'question': 'Does the direction depend on which observations are included?',
            'fraction': SUBSAMPLE_FRACTION,
            'detail': ('Each subset is drawn without replacement and estimated like the full comparison. The range '
                       'reflects ordinary sampling variation as well as the pull of single observations. It is not a '
                       'confidence interval.')}
    rows = len(d.t)
    if rows > SIMULATION_ROW_LIMIT:
        return _not_run(base, rows)
    size = int(round(SUBSAMPLE_FRACTION * rows))

    def variants():
        for _ in range(STABILITY_REPETITIONS):
            keep = np.sort(rng.choice(rows, size, replace=False))
            yield replace(d, t=d.t[keep], y=d.y[keep], x=d.x[keep], target=d.target[keep])

    values, failed = _repeat(variants())
    if len(values) < MINIMUM_SUCCESS_SHARE * STABILITY_REPETITIONS:
        return _too_many_failures(base, STABILITY_REPETITIONS, failed)
    low, high = float(values.min()), float(values.max())
    largest_change = float(np.abs(values - baseline).max())
    same_direction = int((np.sign(values) == np.sign(baseline)).sum())
    numbers = {'repetitions': STABILITY_REPETITIONS, 'successful': int(len(values)), 'minimum': low, 'maximum': high,
               'same_direction': same_direction, 'largest_change': largest_change,
               'relative_change': float(largest_change / abs(baseline)) if baseline else None}
    share = f'{SUBSAMPLE_FRACTION:.0%}'
    if baseline == 0:
        return {**base, **numbers, 'status': 'information',
                'summary': (f'The recorded estimate is exactly zero and has no direction to keep. On {len(values)} '
                            f'random subsets of {share} of the rows it ranged {span(low, high)}.')}
    changed = len(values) - same_direction
    if changed:
        return {**base, **numbers, 'status': 'warning',
                'summary': (f'On {changed} of {len(values)} random subsets of {share} of the rows the estimate changed '
                            f'direction (they range {span(low, high)}; recorded: {show(baseline)}). Its direction depends on '
                            'which observations are included.')}
    return {**base, **numbers, 'status': 'no_flagged_problem',
            'summary': (f'On {len(values)} random subsets of {share} of the rows the estimate kept its direction and '
                        f'ranged {span(low, high)} (recorded: {show(baseline)}).')}


def unobserved_confounding(d, baseline):
    """How strong an unobserved confounder would have to be (Cinelli and Hazlett, 2020).

    For the linear regression of the outcome on the treatment and the adjustment variables,
    an omitted variable that explains a share R2y of the outcome's remaining variance and a
    share R2d of the treatment's changes the estimate by at most

        se * sqrt(df * R2y * R2d / (1 - R2d))

    with se and df from that regression's ordinary (not robust) fit; the identity is exact
    for that fit. The robustness value is the equal share s = R2y = R2d at which the bound
    reaches the estimate itself.
    """
    spec = d.spec
    show, _span = _wording(spec)
    base = {'id': 'unobserved_confounding', 'label': 'Unobserved confounder',
            'question': 'How strong would an unobserved confounder have to be?',
            'model': 'Linear regression of the outcome on the treatment and the adjustment variables, same rows, '
                     'no treatment interactions'}
    fit = _linear_fit(d)
    if fit is None:
        return {**base, 'status': 'unavailable',
                'summary': 'Not assessed: the linear outcome regression cannot be fitted on these rows.'}
    estimate, standard_error, freedom = fit
    t_value = estimate / standard_error
    f_squared = t_value ** 2 / freedom
    robustness_value = _robustness_value(f_squared)
    near_exact = bool(f_squared > NEAR_EXACT_FIT)
    partial_r2 = float(t_value ** 2 / (t_value ** 2 + freedom))
    direction = 1.0 if estimate >= 0 else -1.0
    points = []
    for strength in CONFOUNDER_STRENGTHS:
        bias = float(standard_error * strength * np.sqrt(freedom / (1 - strength)))
        points.append({'confounder_strength': strength, 'bias': bias, 'adjusted_effect': float(estimate - direction * bias)})
    same_model = spec['method'] == 'linear_regression' and not spec['interactions']
    detail = ('Robustness value of Cinelli and Hazlett (2020) for the linear regression of the outcome on the '
              'treatment and the adjustment variables. Whether a confounder of that strength is plausible is a '
              'subject-matter judgement: no threshold separates safe from unsafe.')
    if not same_model:
        detail += (f' The recorded comparison uses another model ({METHODS[spec["method"]]}'
                   + (', with treatment interactions' if spec['interactions'] else '')
                   + f'; estimate {show(baseline)}), so read this as a statement about the linear regression.')
    if spec['outcome_kind'] == 'binary':
        detail += ' For a yes/no outcome this is the linear probability model.'
    if near_exact:
        detail += (' The linear regression fits these rows almost exactly, which observed data rarely do. Check '
                   'that the outcome is not calculated from the treatment or from an adjustment variable.')
    return {**base, 'status': 'information', 'detail': detail, 'same_model_as_recorded': same_model,
            'near_exact_fit': near_exact,
            'estimated_effect': estimate, 'standard_error': standard_error, 'degrees_of_freedom': freedom,
            't_value': float(t_value), 'robustness_value': robustness_value, 'partial_r2_treatment_outcome': partial_r2,
            'points': points,
            'summary': (f'In the linear outcome regression on the same rows ({show(estimate)}), an unobserved confounder '
                        f'would have to explain {robustness_value:.1%} of the remaining variation in both the treatment '
                        'and the outcome to bring the estimate to zero. One that explained all remaining variation in '
                        f'the outcome would still need {partial_r2:.1%} of the treatment\'s.')}


def run_checks(frame, dag, supplied, recorded=None):
    """All checks for one reviewed comparison.

    `recorded` is the stored result of that comparison. When it is given, the estimate and
    the rows must come out as recorded before anything is checked.
    """
    spec = validate_spec(supplied)
    if spec['method'] == 'descriptive_difference':
        raise AnalysisError('A descriptive difference makes no causal claim, so there is nothing for these checks to '
                            'test. Run an adjusted comparison first.', 'unsupported_configuration')
    identify(dag, spec['treatment'], spec['outcome'], [c['name'] for c in spec['covariates']])
    d = prepare(frame, spec)
    baseline = point_estimate(d)
    if recorded is not None:
        same_rows = recorded.get('analysis_rows_sha256') == d.rows_sha256
        was = recorded.get('estimated_effect')
        if not same_rows or not isinstance(was, (int, float)) or not np.isclose(baseline, was, rtol=1e-9, atol=1e-12):
            raise AnalysisError('The recorded estimate could not be reproduced on the saved data, so the checks would '
                                'not refer to it. Run the comparison again, then check it.', 'not_reproduced')
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        margin = _margin(d, recorded)
        checks = [estimator_agreement(d, baseline, margin),
                  placebo_treatment(d, baseline, np.random.default_rng([spec['seed'], 1])),
                  random_covariate(d, baseline, np.random.default_rng([spec['seed'], 2]), margin),
                  data_subsample(d, baseline, np.random.default_rng([spec['seed'], 3])),
                  unobserved_confounding(d, baseline)]
    assessed = [check for check in checks if check['status'] in {'no_flagged_problem', 'warning'}]
    flagged = [check for check in checks if check['status'] == 'warning']
    if not assessed:
        summary = 'None of the checks could be assessed.'
    elif flagged:
        summary = (f'{len(flagged)} of {len(assessed)} assessed checks flagged something: '
                   + ', '.join(check['label'].lower() for check in flagged) + '.')
    else:
        summary = f'None of the {len(assessed)} assessed checks flagged a problem.'
    return {'schema_version': CHECKS_SCHEMA, 'specification': spec, 'method_label': METHODS[spec['method']],
            'estimated_effect': baseline, 'percentage_points': baseline * 100 if spec['outcome_kind'] == 'binary' else None,
            'units': 'probability (0–1)' if spec['outcome_kind'] == 'binary' else spec['units'],
            'target_population': spec['estimand'], 'analysis_rows_sha256': d.rows_sha256, 'sample': d.sample,
            'seed': spec['seed'], 'checks': checks, 'flagged': [check['id'] for check in flagged],
            'summary': summary, 'note': NOTE}
