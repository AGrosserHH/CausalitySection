export const METHODS=[['linear_regression','Linear outcome regression'],['logistic_regression','Logistic outcome regression — risk difference'],['propensity_score_weighting','Propensity weighting'],['propensity_score_matching','Propensity matching — interval unavailable'],['descriptive_difference','Descriptive group difference — not causal']]
export function availableMethods(treatmentKind,outcomeKind){return METHODS.filter(([m])=>!(m==='logistic_regression'&&outcomeKind!=='binary')&&!(treatmentKind==='continuous'&&!['linear_regression','logistic_regression'].includes(m)))}
export function numberText(v){return v===null||v===undefined||v===''||!Number.isFinite(Number(v))?'Not available':Number(v).toFixed(4)}
export const REGRESSION_METHODS=['linear_regression','logistic_regression']
// PN, PS and PNS need two treatment values, a yes/no event and a comparison that claims an effect.
export function causationApplies(form){return form.treatment_kind==='categorical'&&form.outcome_kind==='binary'&&form.method!=='descriptive_difference'}
export function percentRange(limits){
 if(!limits||!limits.every(v=>typeof v==='number'&&Number.isFinite(v)))return 'Not available'
 const [low,high]=limits.map(v=>`${(100*v).toFixed(1)}%`)
 return low===high?low:`${low} to ${high}`
}
// What the effect in one subgroup says about the assumption that the treatment never prevents the event.
const SUBGROUP_READING={contradicts:'Contradicts the assumption',lower_within_chance:'Lower, but within chance',not_lower:'Not lower'}
export function subgroupReading(reading){return SUBGROUP_READING[reading]||'Not assessed'}
// Settings that do not fit the chosen estimator are left out here even if the form still holds them:
// treatment interactions need an outcome regression, a descriptive difference takes no adjustment,
// and ATT/ATC exist only for a two-category treatment. The backend keeps rejecting bad combinations.
export function requestSpec(form,{treatment,outcome,seed,reviewed,independent}){
 const regression=REGRESSION_METHODS.includes(form.method),descriptive=form.method==='descriptive_difference'
 const adjusted=descriptive?[]:form.covariates.filter(c=>c.enabled)
 const subgroups=causationApplies(form)?adjusted.filter(c=>c.subgroup).map(c=>c.name):[]
 return {name:form.name,treatment,outcome,treatment_kind:form.treatment_kind,outcome_kind:form.outcome_kind,control_value:form.control_value,treatment_value:form.treatment_value,
 ...(form.outcome_kind==='binary'?{event_value:form.event_value}:{}),estimand:descriptive||form.treatment_kind==='continuous'?'ATE':form.estimand,method:form.method,units:form.units,
 covariates:adjusted.map(c=>({name:c.name,kind:c.kind,...(c.kind==='nominal'?{reference:c.reference}:{})})),
 interactions:regression?adjusted.filter(c=>c.interaction).map(c=>c.name):[],missing:form.missing,uncertainty:form.uncertainty,confidence:Number(form.confidence),bootstrap_reps:Number(form.bootstrap_reps),seed:seed===''||seed==null?42:Number(seed),...(causationApplies(form)&&form.monotonic_effect?{monotonic_effect:true}:{}),...(subgroups.length?{subgroups}:{}),reviewed:Boolean(reviewed),independent_units:Boolean(independent)}
}
// Checks of a recorded comparison. A check either found nothing, flagged something, reports a number
// that only the reader can judge, or could not be assessed.
const CHECK_STATUS={no_flagged_problem:'no problem flagged',warning:'flagged',information:'for your judgement',unavailable:'not assessed'}
export function checkStatusText(status){return CHECK_STATUS[status]||'not assessed'}
export function effectText(value,binary){
 if(value===null||value===undefined||value===''||!Number.isFinite(Number(value)))return 'Not available'
 return binary?`${(100*Number(value)).toFixed(2)} percentage points`:Number(value).toFixed(4)
}
export function estimateText(row,binary){
 if(row.status==='ok')return effectText(row.estimated_effect,binary)
 return row.status==='not_applicable'?'Does not apply':'Could not be run'
}
export function estimateNote(row){return [row.role==='recorded'?'This comparison.':'',row.note||''].filter(Boolean).join(' ')}
export function histogramRows(h){if(!h?.bin_edges||h.bin_edges.length!==11)return [];return Array.from({length:10},(_,i)=>({label:`${h.bin_edges[i].toFixed(1)}–${h.bin_edges[i+1].toFixed(1)}`,treated:h.treated[i],control:h.control[i]}))}
