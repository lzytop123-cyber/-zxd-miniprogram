<template>
  <section class="manager" aria-label="AI 智能店长">
    <header>
      <div><h2>AI 智能店长</h2><small>{{ report?.store || '单店经营简报' }}</small></div>
      <nav aria-label="统计周期">
        <button v-for="period in periods" :key="period.id" :aria-pressed="range===period.id"
                @click="select(period.id)">{{ period.title }}</button>
      </nav>
    </header>
    <div v-if="!report" class="empty" role="status">
      {{ message || '请先在顶部选择一家门店' }}
      <button v-if="retry" @click="refresh">重新加载</button>
    </div>
    <div v-else class="body">
      <div class="row"><small>{{ report.start }} 至 {{ report.end }} · 截至 {{ report.updated }}（北京时间）</small>
        <div><button @click="refresh">刷新</button> <button @click="download">导出简报</button></div>
      </div>
      <div class="metrics">
        <div v-if="report.ledger"><small>台账净收款</small><strong>¥{{ report.ledger.net }}</strong>
          <small v-if="report.ledger.change!=null">较前期 {{ Number(report.ledger.change)>0?'+':'' }}{{ report.ledger.change }} 元</small>
          <small v-else>今日累计</small></div>
        <div v-if="report.cards"><small>购卡订单</small><strong>{{ total(report.cards) }} 笔</strong><small>按付款时间</small></div>
        <div v-if="report.deals"><small>团购核销</small><strong>{{ total(report.deals) }} 笔</strong><small>按验证时间</small></div>
        <div v-if="report.expiring!=null"><small>今天至第 7 天到期</small><strong>{{ report.expiring }} 张</strong>
          <button class="link" @click="router.push('/period-cards?expiring=1')">查看期限卡 ↗</button></div>
      </div>
      <small v-if="report.ledger">收款 ¥{{ report.ledger.received }}，扣除归属原收款日的退款 ¥{{ report.ledger.refunded }}。仅统计已入账记录，购卡与核销不重复加总。</small>
      <div class="columns">
        <article v-for="group in groups" :key="group.title">
          <h3>{{ group.title }}</h3>
          <small v-if="!group.rows.length">所选周期暂无记录</small>
          <div class="sales">
            <div v-for="(item,i) in group.rows" :key="i" class="sale">
              <span :title="item.name">{{ item.name }}</span>
              <div class="track"><i :style="{width:100*item.count/group.rows[0].count+'%'}"></i></div>
              <b>{{ item.count }}</b>
            </div>
          </div>
        </article>
      </div>
      <article v-if="report.booking?.length">
        <h3>今昨预约 · 含未来时段</h3>
        <div v-for="day in report.booking" :key="day.date" class="booking">
          <b>{{ day.date }}</b>
          <template v-if="day.hours!=null">
            <span>{{ day.hours }} / {{ day.capacity }} 座时</span>
            <span>预约率 {{ day.rate }}%</span>
            <span>{{ day.peak ? '首次高峰 '+day.peak_at+' · '+day.peak+' 席' : '暂无有效预约' }}</span>
          </template>
          <span v-else>休店或无可统计容量</span>
        </div>
        <small>按当前可用座位及营业时间计算，同座重叠时段已合并。实际到店请查看实时占座。</small>
      </article>
      <aside>
        <div class="row"><h3>经营提醒</h3>
          <button v-if="report.ai" class="cta" :disabled="busy" @click="analyze">{{ busy?'正在分析…':'用 DeepSeek 分析' }}</button>
        </div>
        <p v-for="tip in report.tips" :key="tip">{{ tip }}</p>
        <p v-if="!report.tips.length">当前可见数据没有触发到期、净收款下降或预约高峰提醒。</p>
        <small>{{ report.ai?'仅在点击分析后提交本店汇总数字，可能产生模型调用费。':'当前仅显示本地提醒。模型分析需要总部权限及服务端密钥。' }}</small>
        <p v-if="message" role="status">{{ message }}</p>
        <div v-if="answer" class="answer"><b>AI 分析 · 请核实后决策</b><p>{{ answer }}</p></div>
      </aside>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import http from '../api/http'
import { getWorkingStoreId } from '../utils/workingStore'

type Sale={name:string; count:number}
type Day={date:string; hours:number|null; capacity?:number; rate?:number; peak?:number; peak_at?:string}
type Report={
  store:string; start:string; end:string; updated:string; ai:boolean; tips:string[]
  ledger?:{net:string; received:string; refunded:string; change?:string}
  cards?:Sale[]; deals?:Sale[]; booking?:Day[]; expiring?:number
}
const periods=[{id:'today',title:'今天'},{id:'yesterday',title:'昨天'},{id:'week',title:'近 7 天'},{id:'month',title:'近 30 天'}]
const router=useRouter()
const range=ref('today'), report=ref<Report>(), busy=ref(false), retry=ref(false)
const message=ref(''),answer=ref('')
const groups=computed(()=>{
  const list:{title:string; rows:Sale[]}[]=[]
  if(report.value?.cards) list.push({title:'购卡排行 · 笔',rows:report.value.cards})
  if(report.value?.deals) list.push({title:'团购核销排行 · 笔',rows:report.value.deals})
  return list
})
const total=(rows:Sale[])=>rows.reduce((sum,row)=>sum+row.count,0)
const url='/admin/stats/manager'
let version=0
function select(value:string){range.value=value;refresh()}
async function refresh(){
  const id=++version, store_id=getWorkingStoreId()
  report.value=undefined;answer.value='';message.value='';retry.value=false;busy.value=false
  if(!store_id)return
  message.value='正在读取门店汇总…'
  try {
    const res=await http.get<Report>(url,{params:{store_id,window:range.value}})
    if(id!==version)return
    report.value=res.data;message.value=''
  } catch {
    if(id===version){message.value='简报加载失败，请检查网络、门店权限及服务版本。';retry.value=true}
  }
}
async function analyze(){
  const store_id=getWorkingStoreId(),id=version
  if(!store_id||busy.value||!report.value?.ai)return
  answer.value='';message.value='';busy.value=true
  try{
    const res=await http.post<{report:Report;answer:string}>(url+'/analyze',null,
      {params:{store_id,window:range.value},timeout:45000})
    if(id===version){answer.value=res.data.answer;report.value=res.data.report}
  }catch(e:any){
    if(id===version)message.value=e.response?.status===429?'请间隔 30 秒再分析。':'模型暂时不可用，仍可查看本地简报。'
  }finally{if(id===version)busy.value=false}
}
function download(){
  const d=report.value
  if(!d)return
  const lines=[d.store+' · 经营简报',d.start+' 至 '+d.end+'，截至 '+d.updated]
  if(d.ledger)lines.push('台账净收款 ¥'+d.ledger.net+'（收款 '+d.ledger.received+'，归属原收款日退款 '+d.ledger.refunded+'）')
  for(const g of groups.value)lines.push(g.title+' · 共 '+total(g.rows),...g.rows.map(s=>s.name+'  '+s.count))
  if(d.expiring!=null)lines.push('今天至第 7 天到期 '+d.expiring+' 张')
  for(const b of d.booking||[])lines.push(b.date+(b.hours==null?' 无可统计容量':' 预约 '+b.hours+'/'+b.capacity+' 座时，预约率 '+b.rate+'%，峰值 '+b.peak+' 席 '+(b.peak_at||'')))
  lines.push(...d.tips)
  if(answer.value)lines.push('AI 建议（待核实）',answer.value)
  const a=document.createElement('a')
  a.href=URL.createObjectURL(new Blob(['\uFEFF',lines.join('\r\n')],{type:'text/plain;charset=utf-8'}))
  a.download=d.store+'-经营简报-'+d.start+'-'+d.end+'.txt'
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}
onBeforeUnmount(()=>{version++})
defineExpose({refresh})
</script>

<style scoped>
.manager{background:white;border:1px solid #e3e7eb;border-radius:16px;overflow:hidden;color:#233646;font:14px/1.6 system-ui,"Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
header,.row,nav{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
header{padding:19px 24px;background:#143d41;color:white}
header small{color:#c2dfd8}h2,h3{margin:0;font-size:19px}h3{font-size:15px}small{color:#5e7278;font-size:12px}
.body,.empty{padding:18px 24px}button{font:inherit;font-size:13px;cursor:pointer;border:1px solid #d8e1e2;color:#205457;border-radius:7px;padding:5px 10px;background:white}
button:hover{border-color:#109480}button:disabled{opacity:.6;cursor:wait}nav{gap:3px}nav button{color:white;background:transparent;border-color:transparent}nav button[aria-pressed=true]{background:#d5f7e5;color:#123f3c}
.metrics,.columns,.booking{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(165px,100%),1fr));gap:12px;margin:14px 0}
.metrics>div{padding:12px 16px;background:#f3f7f6;border-radius:10px}
strong{display:block;font-size:23px;overflow-wrap:anywhere}.link{padding:0;border:none;background:none;color:#0c7369}
.columns{grid-template-columns:repeat(auto-fit,minmax(min(305px,100%),1fr));gap:22px}
article{border-top:1px solid #e6ecec;padding:15px 0 5px;min-width:0}
.sales{max-height:172px;overflow:auto}.sale{display:grid;grid-template-columns:minmax(0,1.7fr) 1fr 3em;gap:8px;align-items:center;padding:6px 0}
.sale span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.sale b{text-align:right}
.track{background:#edf2f1;border-radius:6px;overflow:hidden}i{display:block;height:7px;background:#22887b}
article:nth-child(2) i{background:#cb882e}.booking{margin:8px 0}
aside{background:#f1f7f5;padding:15px 18px;margin-top:15px;border-radius:10px}.cta{color:white;background:#11695f;border-color:#11695f}
p{margin:6px 0;white-space:pre-wrap;overflow-wrap:anywhere}.answer{margin-top:12px;border-top:1px solid #cee3dd;padding-top:12px}
@media(max-width:600px){header,.body{padding:14px}.metrics,.booking{grid-template-columns:1fr 1fr}.metrics>div{padding:9px}strong{font-size:18px}nav button{padding:4px 6px}}
</style>
