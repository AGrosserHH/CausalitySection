import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
const mocks=vi.hoisted(()=>({get:vi.fn(),post:vi.fn(),state:{seed:42,pending:0}}))
vi.mock('../workspace/client.js',()=>({default:{get:mocks.get,post:mocks.post},workspaceState:mocks.state}))
import AnalysisPanel from '../components/AnalysisPanel.vue'
import CausationProbabilities from '../components/CausationProbabilities.vue'
const schema={state_id:'fixed',effective_data:'raw',warning:'Review assumptions',suggested_adjustment:['X'],columns:[{name:'T',suggested_kind:'numeric',levels:['0','1'],unique_count:2},{name:'Y',suggested_kind:'numeric',levels:['0','1'],unique_count:2},{name:'X',suggested_kind:'numeric',levels:[],unique_count:100}],dag:{}}
function app(){return mount(AnalysisPanel,{props:{graphId:1,variables:[{id:1,name:'T'},{id:2,name:'Y'},{id:3,name:'X'}],treatmentId:1,outcomeId:2,prepareGraph:async()=>true}})}
function button(w,label){return w.findAll('button').find(b=>b.text()===label)}
describe('Reviewed comparison panel',()=>{
 beforeEach(()=>{vi.clearAllMocks();mocks.get.mockImplementation(url=>Promise.resolve({data:url.includes('schema')?schema:{runs:[]}}))})
 it('review fetch does not estimate',async()=>{const w=app();await button(w,'Review current data and graph').trigger('click');await flushPromises();expect(mocks.post).not.toHaveBeenCalled();expect(button(w,'Run reviewed comparison').attributes('disabled')).toBeDefined()})
 it('binary event is not inferred silently',async()=>{const w=app();await button(w,'Review current data and graph').trigger('click');await flushPromises();const label=w.findAll('label').find(l=>l.text().startsWith('Event coded as 1'));expect(label.find('select').element.value).toBe('')})
 it('sends explicit reviewed comparison',async()=>{const w=app();await button(w,'Review current data and graph').trigger('click');await flushPromises();const event=w.findAll('label').find(l=>l.text().startsWith('Event coded as 1'));await event.find('select').setValue('1');const checkboxes=w.findAll('fieldset').at(-1).findAll('input[type=checkbox]');for(const cb of checkboxes)await cb.setValue(true);mocks.post.mockRejectedValue(new Error('test stop'));await button(w,'Run reviewed comparison').trigger('click');await flushPromises();const payload=mocks.post.mock.calls[0][1];expect(payload.state_id).toBe('fixed');expect(payload.specification.control_value).toBe('0');expect(payload.specification.event_value).toBe('1');expect(payload.specification.reviewed).toBe(true)})
 async function reviewed(){const w=app();await button(w,'Review current data and graph').trigger('click');await flushPromises();await w.findAll('label').find(l=>l.text().startsWith('Event coded as 1')).find('select').setValue('1');return w}
 async function runAndCapture(w){for(const cb of w.findAll('fieldset').at(-1).findAll('input[type=checkbox]'))await cb.setValue(true);mocks.post.mockRejectedValue(new Error('test stop'));await button(w,'Run reviewed comparison').trigger('click');await flushPromises();return mocks.post.mock.calls[0][1].specification}
 const methodSelect=w=>w.findAll('label').find(l=>l.text().startsWith('Method')).find('select')
 const interaction=w=>w.find('input[aria-label="Treatment interaction with X"]')
 it('switching to an estimator without interactions clears them',async()=>{
  // A ticked interaction used to stay active behind its disabled checkbox, and the backend then rejected the request.
  const w=await reviewed();await interaction(w).setValue(true);expect(interaction(w).element.checked).toBe(true)
  await methodSelect(w).setValue('propensity_score_weighting');await flushPromises()
  expect(interaction(w).element.checked).toBe(false);expect(interaction(w).attributes('disabled')).toBeDefined()
  const spec=await runAndCapture(w);expect(spec.method).toBe('propensity_score_weighting');expect(spec.interactions).toEqual([]);expect(spec.covariates.map(c=>c.name)).toEqual(['X'])
 })
 it('an interaction stays when switching between the two regressions',async()=>{
  const w=await reviewed();await interaction(w).setValue(true);await methodSelect(w).setValue('logistic_regression');await flushPromises()
  expect(interaction(w).element.checked).toBe(true);const spec=await runAndCapture(w);expect(spec.interactions).toEqual(['X'])
 })
 it('a descriptive difference sends no adjustment and keeps the selection for later',async()=>{
  const w=await reviewed();const adjust=()=>w.find('input[aria-label="Adjust for X"]')
  await methodSelect(w).setValue('descriptive_difference');await flushPromises()
  expect(adjust().element.checked).toBe(true);expect(adjust().attributes('disabled')).toBeDefined()
  const spec=await runAndCapture(w);expect(spec.covariates).toEqual([]);expect(spec.interactions).toEqual([]);expect(spec.estimand).toBe('ATE')
 })
 // Checks of a recorded comparison
 const recorded={run_id:'run-1',analysis_kind:'backdoor_assumption_conditional',specification:{name:'Two-year contract',outcome_kind:'binary'},estimated_effect:-.2586,units:'probability (0–1)',percentage_points:-25.86,
  method_label:'Linear outcome regression',target_population:'ATE',sample:{analysis:5570,target:5570},confidence_interval:{status:'unavailable',reason:'Not requested.'},warnings:[],
  diagnostics:{note:'Heuristic diagnostics.',balance:[],propensity_model:'Standardized L2 logistic propensity model'}}
 const checked={run_id:'checks-1',comparison:{run_id:'run-1',name:'Two-year contract'},specification:{outcome_kind:'binary'},flagged:['estimator_agreement'],
  summary:'1 of 4 assessed checks flagged something: other estimators, same comparison.',note:'These checks probe how stable the calculation is on these data.',
  checks:[
   {id:'estimator_agreement',label:'Other estimators, same comparison',question:'Does the answer depend on the estimator?',status:'warning',summary:'The 4 adjusted estimators differ by 31% of the largest estimate.',detail:'Every estimator uses the rows of the recorded comparison.',
    estimates:[{method:'linear_regression',label:'Linear outcome regression',role:'recorded',status:'ok',estimated_effect:-.2586,note:''},
     {method:'propensity_score_weighting',label:'Propensity weighting',role:'alternative',status:'error',estimated_effect:null,note:'Numerically extreme propensities.'},
     {method:'propensity_score_matching',label:'Propensity matching',role:'alternative',status:'not_applicable',estimated_effect:null,note:'Matching needs at least one adjustment variable.'},
     {method:'unadjusted',label:'Unadjusted difference, same rows',role:'reference',status:'ok',estimated_effect:-.3988,note:'Shown for scale.'}]},
   {id:'placebo_treatment',label:'Shuffled treatment',question:'Does the estimate stand out from chance?',status:'no_flagged_problem',summary:'As far from zero as the recorded estimate in 0 of 100 runs.'},
   {id:'data_subsample',label:'Random subsets of the rows',question:'Does the direction depend on which observations are included?',status:'unavailable',summary:'Not run: limited to 10,000 observations.'},
   {id:'unobserved_confounding',label:'Unobserved confounder',question:'How strong would an unobserved confounder have to be?',status:'information',summary:'An unobserved confounder would have to explain 18.2%.',points:[{confounder_strength:.05,bias:.0686,adjusted_effect:-.19}]}]}
 async function recordedPanel(result=recorded){
  const w=await reviewed();for(const cb of w.findAll('fieldset').at(-1).findAll('input[type=checkbox]'))await cb.setValue(true)
  mocks.post.mockResolvedValueOnce({data:result});await button(w,'Run reviewed comparison').trigger('click');await flushPromises();return w
 }
 const checksButton=w=>button(w,'Run checks for this comparison')
 it('checks name the recorded run and send nothing else',async()=>{
  // The comparison is not described a second time, so the checks cannot use other settings than it did.
  const w=await recordedPanel();expect(w.find('.checks').text()).not.toContain('assessed checks')
  mocks.post.mockResolvedValueOnce({data:checked});await checksButton(w).trigger('click');await flushPromises()
  expect(mocks.post.mock.calls.at(-1)).toEqual(['/api/analysis/checks/',{run_id:'run-1'}])
  const text=w.find('.checks').text()
  expect(text).toContain('1 of 4 assessed checks flagged something')
  expect(w.findAll('.check h5').map(h=>h.text())).toEqual(['Other estimators, same comparison flagged','Shuffled treatment no problem flagged','Random subsets of the rows not assessed','Unobserved confounder for your judgement'])
  const rows=w.findAll('.check').at(0).findAll('tbody tr').map(r=>r.findAll('th,td').map(c=>c.text()))
  expect(rows).toEqual([['Linear outcome regression','-25.86 percentage points','This comparison.'],['Propensity weighting','Could not be run','Numerically extreme propensities.'],
   ['Propensity matching','Does not apply','Matching needs at least one adjustment variable.'],['Unadjusted difference, same rows','-39.88 percentage points','Shown for scale.']])
  expect(w.findAll('.check').at(3).findAll('tbody tr').map(r=>r.text())).toEqual(['5%-19.00 percentage points'])
 })
 // PN, PS and PNS
 const item=(id,lower,upper,value=null)=>({id,label:`Name of ${id}`,question:`Question of ${id}?`,observations:10,status:'available',lower,upper,value,answer:`Answer of ${id}.`,interval:{lower:lower-.01,upper}})
 const causation={status:'available',reason:'',monotonic_effect_assumed:false,single_values:false,quantities:[item('PN',.856,1),item('PS',.226,.255),item('PNS',.321,.373)],
  interval:{status:'available',level:.95},shares:{},basis:'With T = 1, 42.7% had Y = 1.',notes:['PN rests on only 4 observations.'],reference:'Tian and Pearl (2000)'}
 const causationText=w=>w.find('.causation').text()
 it('shows PN, PS and PNS with their question, the interval and an explanation',async()=>{
  const w=await recordedPanel({...recorded,probabilities_of_causation:causation})
  expect(w.findAll('.causation table').at(0).findAll('tbody tr').map(r=>r.findAll('td').map(c=>c.text()))).toEqual([['Question of PN?','Answer of PN.','84.6% to 100.0%'],['Question of PS?','Answer of PS.','21.6% to 25.5%'],['Question of PNS?','Answer of PNS.','31.1% to 37.3%']])
  for(const part of ['Ranges: every value in between','95% bootstrap interval','With T = 1, 42.7% had Y = 1.','PN rests on only 4 observations.','Why a range?','When is there a single value?','do not report a single number'])expect(causationText(w)).toContain(part)
  // Three uncertainties that are easily taken for one another.
  expect(w.findAll('.uncertainties tbody th').map(h=>h.element.firstChild.textContent)).toEqual(['Range','Bootstrap interval','Sensitivity'])
 })
 it('says why there are none, or why an interval is missing',async()=>{
  const w=await recordedPanel({...recorded,probabilities_of_causation:{status:'not_applicable',reason:'They need an outcome with two values.'}})
  expect(causationText(w)).toContain('Not available. They need an outcome with two values.');expect(w.find('.causation table').exists()).toBe(false)
  const matching={...causation,single_values:true,quantities:causation.quantities.map(q=>({...q,interval:null})),interval:{status:'unavailable',reason:'Not valid for matching.'}}
  const m=await recordedPanel({...recorded,probabilities_of_causation:matching})
  expect(causationText(m)).toContain('Sampling uncertainty unavailable: Not valid for matching.');expect(causationText(m)).toContain('Single values under your assumption')
  // A run recorded before these quantities existed.
  expect((await recordedPanel()).find('.causation').exists()).toBe(false)
 })
 it('says how many bootstrap samples each interval rests on, and why some were rejected',async()=>{
  const shown=async counts=>causationText(await recordedPanel({...recorded,probabilities_of_causation:{...causation,interval:{...causation.interval,requested_replicates:200,...counts}}}))
  const all=await shown({successful_replicates_by_quantity:{PN:200,PS:200,PNS:200},rejected_replicates:{impossible_shares:0,failed_fits:0}})
  expect(all).toContain('Bootstrap samples used: 200 of 200.');expect(all).not.toContain('rejected because')
  const mixed=await shown({successful_replicates_by_quantity:{PN:181,PS:185,PNS:185},rejected_replicates:{impossible_shares:12,failed_fits:3}})
  expect(mixed).toContain('Bootstrap samples used, of 200: PN 181, PS 185, PNS 185. 12 rejected because the model put a share outside 0–100%; 3 rejected because the model could not be fitted.')
  // Recorded before the counts existed.
  expect(await shown({})).not.toContain('Bootstrap samples used')
 })
 it('asks for the assumption only where it applies, and sends it only when ticked',async()=>{
  const w=await reviewed(),assumption=()=>w.findAll('label').find(l=>l.text().startsWith('For PN, PS and PNS'))
  const sent=()=>{mocks.post.mockClear();return runAndCapture(w)}
  expect((await sent())).not.toHaveProperty('monotonic_effect')
  await assumption().find('input').setValue(true);expect((await sent()).monotonic_effect).toBe(true)
  await methodSelect(w).setValue('descriptive_difference');await flushPromises()
  expect(assumption()).toBeUndefined();expect((await sent())).not.toHaveProperty('monotonic_effect')
 })
 it('lets adjustment variables be selected for the subgroup check',async()=>{
  const w=await reviewed(),choice=()=>w.find('input[aria-label="Check in subgroups of X"]')
  await choice().setValue(true);expect((await runAndCapture(w)).subgroups).toEqual(['X'])
  await w.find('input[aria-label="Adjust for X"]').setValue(false);expect(choice().attributes('disabled')).toBeDefined()
  await methodSelect(w).setValue('descriptive_difference');await flushPromises();expect(choice().exists()).toBe(false)
 })
 it('shows the effect in each subgroup and what it says about the assumption',async()=>{
  const row=(label,effect,interval,reading,note='')=>({variable:'X',label,observations:500,treated:250,effect,interval,reading,note})
  const subgroup_check={status:'contradicted',summary:'The treatment lowers the share in 1 of 4 subgroups.',method:'Intervals hold for all 4 together.',level:.95,variables:['X'],subgroups:[
   row('X = a',-.21,{lower:-.31,upper:-.11},'contradicts'),row('X = b',-.02,{lower:-.12,upper:.08},'lower_within_chance'),row('X = c',.25,{lower:.15,upper:.35},'not_lower'),row('X = d',null,null,'not_assessed','Too few cases.')]}
  const w=await recordedPanel({...recorded,probabilities_of_causation:{...causation,subgroup_check}}),text=w.find('.subgroups').text()
  expect(text).toContain('Assumption contradicted. The treatment lowers the share in 1 of 4 subgroups.');expect(text).toContain('Small opposite effects easily go unnoticed')
  expect(w.findAll('.subgroups tbody tr').map(r=>r.findAll('th,td').map(c=>c.text()))).toEqual([
   ['X = a','500','-21.00 percentage points','-31.0 to -11.0','Contradicts the assumption'],['X = b','500','-2.00 percentage points','-12.0 to 8.0','Lower, but within chance'],
   ['X = c','500','25.00 percentage points','15.0 to 35.0','Not lower'],['X = d','500','Not available','Not available','Not assessedToo few cases.']])
  // Nothing selected, or recorded before the check existed.
  for(const none of [{subgroup_check:null},{}])expect((await recordedPanel({...recorded,probabilities_of_causation:{...causation,...none}})).find('.subgroups').exists()).toBe(false)
 })
 it('keeps subgroups apart that were recorded under the same label',async()=>{
  // Two values that four decimals did not tell apart. Rows keyed by their label were mixed up when another run was shown.
  const row=(label,observations)=>({variable:'X',label,observations,treated:1,effect:null,interval:null,reading:'not_assessed',note:''})
  const check=subgroups=>({...causation,subgroup_check:{status:'not_assessed',summary:'No subgroup could be assessed.',method:'',level:.95,variables:['X'],subgroups}})
  const warn=vi.spyOn(console,'warn').mockImplementation(()=>{})
  const w=mount(CausationProbabilities,{props:{data:check([row('X = 0',10),row('X = 0',20),row('X above 0',30)])}})
  await w.setProps({data:check([row('X above 0',31),row('X = 0',11),row('X = 0',21)])})
  expect(w.findAll('.subgroups tbody tr').map(r=>r.findAll('th,td').slice(0,2).map(c=>c.text()))).toEqual([['X above 0','31'],['X = 0','11'],['X = 0','21']])
  expect(warn.mock.calls.map(call=>String(call[0])).filter(text=>text.includes('Duplicate keys'))).toEqual([]);warn.mockRestore()
 })
 it('compares the ranges of the other methods, if the checks have them',async()=>{
  const [first,...others]=checked.checks,ranges={PN:[.605,1],PS:null,PNS:[.259,.384]}
  const w=await recordedPanel();mocks.post.mockResolvedValueOnce({data:{...checked,checks:[{...first,estimates:first.estimates.map((e,i)=>i?e:{...e,probabilities_of_causation:ranges})},...others]}})
  await checksButton(w).trigger('click');await flushPromises()
  const rows=w.findAll('.check').at(0).findAll('tbody tr').map(r=>r.findAll('td').map(c=>c.text()).slice(1,4))
  expect(rows).toEqual([['60.5% to 100.0%','Not available','25.9% to 38.4%'],['–','–','–'],['–','–','–'],['–','–','–']])
 })
 it('a refused check is explained next to the button',async()=>{
  const w=await recordedPanel();mocks.post.mockRejectedValueOnce({response:{data:{error:'The saved data, the graph or the application changed after this comparison was recorded.'}}})
  await checksButton(w).trigger('click');await flushPromises()
  expect(w.find('.checks [role=alert]').text()).toContain('changed after this comparison was recorded');expect(w.find('.checks').text()).not.toContain('assessed checks')
 })
 it('checks of an earlier run are not shown under a newer result',async()=>{
  const w=await recordedPanel();mocks.post.mockResolvedValueOnce({data:checked});await checksButton(w).trigger('click');await flushPromises()
  expect(w.find('.checks').text()).toContain('assessed checks')
  mocks.post.mockResolvedValueOnce({data:{...recorded,run_id:'run-2'}});await button(w,'Run reviewed comparison').trigger('click');await flushPromises()
  expect(w.find('.checks').text()).not.toContain('assessed checks');expect(checksButton(w).exists()).toBe(true)
 })
 it('a descriptive difference offers no checks',async()=>{
  const w=await recordedPanel({...recorded,analysis_kind:'descriptive'})
  expect(checksButton(w)).toBeUndefined();expect(w.find('.checks').text()).toContain('makes no causal claim')
 })
 // Comparing two recorded runs
 const named=['A','B','C','D'].map(id=>({id,name:`Run ${id}`,created_at:'2026-12-13'}))
 const disagreeing={comparable_scale_and_sample:true,effects:[-.26,-.38],difference:-.12,relative_difference:.32,disagreement:'These two specifications differ by 32% of the larger estimate.'}
 async function comparePanel(){
  mocks.get.mockImplementation(url=>Promise.resolve({data:url.includes('schema')?schema:{runs:named}}))
  const w=app();await button(w,'Refresh named runs').trigger('click');await flushPromises();return w
 }
 const runSelect=(w,label)=>w.findAll('label').find(l=>l.text().startsWith(label)).find('select')
 const choose=async(w,first,second)=>{await runSelect(w,'First run').setValue(first);await runSelect(w,'Second run').setValue(second)}
 const compareButton=w=>button(w,'Compare recorded specifications')
 it('a comparison of two runs disappears when other runs are selected',async()=>{
  // The warning about runs A and B used to stay on screen under the selection C and D.
  const w=await comparePanel();await choose(w,'A','B');mocks.post.mockResolvedValueOnce({data:disagreeing})
  await compareButton(w).trigger('click');await flushPromises()
  expect(mocks.post.mock.calls.at(-1)).toEqual(['/api/analysis/compare/',{run_ids:['A','B']}])
  expect(w.text()).toContain('The two runs disagree.');expect(w.find('pre').text()).toContain('"run_ids"')
  await runSelect(w,'First run').setValue('C')
  expect(w.text()).not.toContain('The two runs disagree.');expect(w.find('pre').exists()).toBe(false)
 })
 it('a failed comparison leaves no earlier result on screen',async()=>{
  const w=await comparePanel();await choose(w,'A','B');mocks.post.mockResolvedValueOnce({data:disagreeing})
  await compareButton(w).trigger('click');await flushPromises();expect(w.text()).toContain('The two runs disagree.')
  mocks.post.mockRejectedValueOnce({response:{data:{error:'Run not found in this session.'}}})
  await compareButton(w).trigger('click');await flushPromises()
  expect(w.text()).toContain('Run not found in this session.');expect(w.text()).not.toContain('The two runs disagree.');expect(w.find('pre').exists()).toBe(false)
 })
 it('an answer that arrives after the selection changed is dropped',async()=>{
  const w=await comparePanel();await choose(w,'A','B');let answer
  mocks.post.mockReturnValueOnce(new Promise(resolve=>{answer=resolve}))
  await compareButton(w).trigger('click');await choose(w,'C','D')
  answer({data:disagreeing});await flushPromises()
  expect(w.text()).not.toContain('The two runs disagree.');expect(w.find('pre').exists()).toBe(false)
 })
 it('a difference within the uncertainty of the runs is a note, not a warning',async()=>{
  const w=await comparePanel();await choose(w,'A','B')
  mocks.post.mockResolvedValueOnce({data:{...disagreeing,disagreement:'',within_uncertainty:'The two estimates differ by 50% of the larger one, but the difference is smaller than one standard error of the estimate.'}})
  await compareButton(w).trigger('click');await flushPromises()
  expect(w.find('[role=note]').text()).toContain('smaller than one standard error');expect(w.text()).not.toContain('The two runs disagree.')
 })
})
