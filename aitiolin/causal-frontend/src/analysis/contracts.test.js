import { describe, expect, it } from 'vitest'
import { availableMethods, causationApplies, checkStatusText, effectText, estimateNote, estimateText, percentRange, requestSpec } from './contracts.mjs'

const form=overrides=>({name:'Test',treatment_kind:'categorical',outcome_kind:'binary',control_value:'0',treatment_value:'1',event_value:'1',estimand:'ATT',method:'linear_regression',units:'',missing:'error',uncertainty:'auto',confidence:.95,bootstrap_reps:200,
  covariates:[{name:'X',kind:'numeric',enabled:true,interaction:true},{name:'Region',kind:'nominal',reference:'A',enabled:true,interaction:false},{name:'Off',kind:'numeric',enabled:false,interaction:true}],...overrides})
const context={treatment:'T',outcome:'Y',seed:42,reviewed:true,independent:true}

describe('reviewed comparison request',()=>{
  it('sends interactions only for enabled variables and only with an outcome regression',()=>{
    expect(requestSpec(form(),context).interactions).toEqual(['X'])
    expect(requestSpec(form({method:'logistic_regression'}),context).interactions).toEqual(['X'])
    for(const method of ['propensity_score_weighting','propensity_score_matching']){
      const spec=requestSpec(form({method}),context)
      expect(spec.interactions).toEqual([])
      expect(spec.covariates.map(c=>c.name)).toEqual(['X','Region'])
      expect(spec.estimand).toBe('ATT')
    }
  })
  it('sends no adjustment and the whole-sample target for a descriptive difference',()=>{
    const spec=requestSpec(form({method:'descriptive_difference'}),context)
    expect(spec.covariates).toEqual([]);expect(spec.interactions).toEqual([]);expect(spec.estimand).toBe('ATE')
  })
  it('sends the whole-sample target for a continuous treatment',()=>{
    expect(requestSpec(form({treatment_kind:'continuous'}),context).estimand).toBe('ATE')
  })
  it('sends the assumption behind single PN, PS and PNS values only when it is made and applies',()=>{
    expect(requestSpec(form(),context)).not.toHaveProperty('monotonic_effect')
    expect(requestSpec(form({monotonic_effect:true}),context).monotonic_effect).toBe(true)
    for(const other of [{outcome_kind:'continuous'},{treatment_kind:'continuous'},{method:'descriptive_difference'}]){
      expect(causationApplies(form(other))).toBe(false)
      expect(requestSpec(form({monotonic_effect:true,...other}),context)).not.toHaveProperty('monotonic_effect')
    }
  })
  it('sends the subgroups to check only for adjustment variables and where the check applies',()=>{
    const covariates=[{name:'X',kind:'numeric',enabled:true,subgroup:true},{name:'Z',kind:'numeric',enabled:false,subgroup:true},{name:'W',kind:'numeric',enabled:true}]
    expect(requestSpec(form({covariates}),context).subgroups).toEqual(['X'])
    expect(requestSpec(form({covariates:covariates.slice(1)}),context)).not.toHaveProperty('subgroups')
    for(const other of [{outcome_kind:'continuous'},{treatment_kind:'continuous'},{method:'descriptive_difference'}])expect(requestSpec(form({covariates,...other}),context)).not.toHaveProperty('subgroups')
  })
  it('offers only the methods that fit the variable types',()=>{
    const names=(t,o)=>availableMethods(t,o).map(([m])=>m)
    expect(names('categorical','continuous')).not.toContain('logistic_regression')
    expect(names('continuous','binary')).toEqual(['linear_regression','logistic_regression'])
  })
})

describe('checks of a recorded comparison',()=>{
  it('words every status and treats an unknown one as not assessed',()=>{
    expect(['no_flagged_problem','warning','information','unavailable','something_new'].map(checkStatusText))
      .toEqual(['no problem flagged','flagged','for your judgement','not assessed','not assessed'])
  })
  it('shows a range in percent, and no range where there is none',()=>{
    expect(percentRange([.6054,1])).toBe('60.5% to 100.0%')
    expect(percentRange([.25,.25004])).toBe('25.0%')
    for(const none of [null,undefined,[null,1],[NaN,1]])expect(percentRange(none)).toBe('Not available')
  })
  it('shows a risk difference in percentage points and anything else as a number',()=>{
    expect(effectText(-.2586,true)).toBe('-25.86 percentage points')
    expect(effectText(1.23456,false)).toBe('1.2346')
    expect(effectText(0,true)).toBe('0.00 percentage points')
  })
  it('never shows a missing estimate as zero',()=>{
    for(const missing of [null,undefined,'',NaN])expect(effectText(missing,true)).toBe('Not available')
    expect(estimateText({status:'error',estimated_effect:null},true)).toBe('Could not be run')
    expect(estimateText({status:'not_applicable',estimated_effect:null},false)).toBe('Does not apply')
    expect(estimateText({status:'ok',estimated_effect:.5},false)).toBe('0.5000')
  })
  it('marks the estimate of the comparison itself',()=>{
    expect(estimateNote({role:'recorded',note:''})).toBe('This comparison.')
    expect(estimateNote({role:'alternative',note:'Without the treatment interactions.'})).toBe('Without the treatment interactions.')
    expect(estimateNote({role:'reference'})).toBe('')
  })
})
