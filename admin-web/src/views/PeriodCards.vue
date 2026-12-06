<template>
  <el-card>
    <template #header>
      <div class="header-row">
        <span>期限卡</span>
        <div class="right">
          <el-input
            v-model="keyword"
            placeholder="手机号 / 昵称 / 卡名 / 用户ID"
            clearable
            style="width:210px"
            @keyup.enter="search"
            @clear="search"
          />
          <el-select v-model="cardType" clearable placeholder="卡类型" style="width:110px" @change="search">
            <el-option v-for="t in cardTypes" :key="t.value" :label="t.label" :value="t.value" />
          </el-select>
          <el-select v-model="statusFilter" clearable placeholder="状态" style="width:120px" @change="search">
            <el-option label="有效" value="active" />
            <el-option label="7天内到期" value="expiring" />
            <el-option label="失效" value="inactive" />
          </el-select>
          <el-button type="primary" @click="search">查询</el-button>
          <el-button @click="resetFilters">重置</el-button>
          <el-button type="success" @click="openIssue">手动发放</el-button>
        </div>
      </div>
    </template>

    <!-- 手机端卡片列表 -->
    <div v-if="isMobile" v-loading="loading" class="m-card-list">
      <div v-for="row in list" :key="row.id" class="m-card">
        <div class="m-card-head">
          <div>
            <div class="m-card-title">{{ row.card_name }}</div>
            <div class="m-card-sub">{{ row.user_nickname || '-' }} · ID {{ row.user_id }}<span v-if="row.user_phone"> · {{ row.user_phone }}</span></div>
          </div>
          <el-tag :type="row.status === 1 ? 'success' : 'info'" size="small">
            {{ row.status === 1 ? '有效' : '失效' }}
          </el-tag>
        </div>
        <div class="m-card-grid">
          <div class="m-card-field">
            <span class="k">类型 / 来源</span>
            <span class="v">{{ cardTypeLabel(row.card_type) }} · {{ sourceLabel(row.source) }}</span>
          </div>
          <div class="m-card-field">
            <span class="k">余量</span>
            <span class="v">
              <template v-if="row.remaining_hours != null">{{ row.remaining_hours }}h<span v-if="row.total_hours != null"> / {{ row.total_hours }}h</span></template>
              <template v-else-if="row.remaining_sessions != null">{{ row.remaining_sessions }}次</template>
              <template v-else>-</template>
            </span>
          </div>
          <div class="m-card-field full">
            <span class="k">有效期</span>
            <span class="v">{{ row.validity_range || formatValidityRange(row) }}<span v-if="validityHint(row)" class="sub"> · {{ validityHint(row) }}</span></span>
          </div>
        </div>
        <div class="m-card-actions">
          <el-button size="small" type="primary" plain @click="openEdit(row)">运维</el-button>
          <el-button v-if="row.status === 1" size="small" type="danger" plain @click="revoke(row)">作废</el-button>
        </div>
      </div>
      <div v-if="!loading && !list.length" class="m-empty">暂无期限卡</div>
    </div>

    <el-table v-else :data="list" v-loading="loading" stripe :row-class-name="cardRowClass">
      <el-table-column prop="id" label="ID" width="66" />
      <el-table-column label="用户" min-width="150">
        <template #default="{ row }">
          <div>
            <button type="button" class="user-link" @click="openUserDrawer(row.user_id, 'cards')">
              {{ row.user_nickname || `用户#${row.user_id}` }}
            </button>
          </div>
          <div class="sub">
            ID {{ row.user_id }}
            <span v-if="row.user_phone" class="copy-inline" title="点击复制手机号" @click="copyText(row.user_phone, '手机号')"> · {{ row.user_phone }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="card_name" label="卡名称" min-width="150" show-overflow-tooltip />
      <el-table-column label="类型" width="90">
        <template #default="{ row }">{{ cardTypeLabel(row.card_type) }}</template>
      </el-table-column>
      <el-table-column label="余量" width="135">
        <template #default="{ row }">
          <div>
            <span v-if="row.remaining_hours != null">{{ row.remaining_hours }}小时</span>
            <span v-if="row.total_hours != null" class="sub"> / 共{{ row.total_hours }}h</span>
            <span v-else-if="row.remaining_sessions != null">{{ row.remaining_sessions }}次</span>
            <span v-else>-</span>
          </div>
          <div v-if="row.card_type === 'hourly' && row.allow_multi_use != null" class="sub">
            {{ row.allow_multi_use ? '可分次扣减' : '一次性核销' }}
          </div>
        </template>
      </el-table-column>
      <el-table-column label="有效期" min-width="230">
        <template #default="{ row }">
          <div>{{ row.validity_range || formatValidityRange(row) }}</div>
          <div v-if="row.face_validity_days || row.period_pass_days" class="sub">
            <span v-if="row.face_validity_days">卡面 {{ row.face_validity_days }} 天</span>
            <span v-if="row.face_validity_days && row.period_pass_days"> · </span>
            <span v-if="row.period_pass_days">连约 {{ row.period_pass_days }} 天</span>
          </div>
          <div v-if="row.usage_rule" class="sub">{{ row.usage_rule }}</div>
          <div v-else-if="validityHint(row)" class="sub">{{ validityHint(row) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="来源" width="105">
        <template #default="{ row }">{{ sourceLabel(row.source) }}</template>
      </el-table-column>
      <el-table-column prop="status" label="状态" width="76">
        <template #default="{ row }">
          <el-tag :type="row.status === 1 ? 'success' : 'info'" size="small">
            {{ row.status === 1 ? '有效' : '失效' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="发放时间" width="165">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="125" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" @click="openEdit(row)">运维</el-button>
          <el-button v-if="row.status === 1" link type="danger" @click="revoke(row)">作废</el-button>
        </template>
      </el-table-column>
    </el-table>

    <div class="pager">
      <el-pagination
        v-model:current-page="page"
        :total="total"
        :layout="isMobile ? 'prev, pager, next' : 'total, prev, pager, next'"
        @current-change="load"
      />
    </div>

    <el-dialog v-model="issueVisible" title="手动发放期限卡" :width="isMobile ? '94%' : '520px'">
      <el-form :model="issueForm" label-width="100px">
        <el-form-item label="选择学员">
          <el-select
            v-model="issueForm.user_id"
            filterable
            remote
            reserve-keyword
            clearable
            placeholder="输入手机号 / 昵称 / 用户ID 搜索"
            :remote-method="searchUsers"
            :loading="userSearching"
            style="width:100%"
          >
            <el-option
              v-for="u in userOptions"
              :key="u.id"
              :label="`${u.nickname || '未命名'} (${u.phone || '无手机'} · ID ${u.id})`"
              :value="u.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="门店">
          <el-select
            v-model="issueForm.store_id"
            :clearable="stores.length > 1"
            :disabled="stores.length === 1"
            placeholder="请选择门店"
            style="width:100%"
          >
            <el-option v-for="s in stores" :key="s.id" :label="s.name" :value="s.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="卡类型">
          <el-select v-model="issueForm.card_type" style="width:100%">
            <el-option v-for="t in cardTypes" :key="t.value" :label="t.label" :value="t.value" />
          </el-select>
        </el-form-item>
        <el-form-item label="数值">
          <el-input-number v-model="issueForm.reward_value" :min="1" style="width:100%" />
          <div class="hint">小时卡=小时数；次卡=次数；天卡=使用天数（填1为单日卡，默认90天内任选1天使用）；周/月/季/夜读=连约天数</div>
        </el-form-item>
        <el-form-item v-if="issueForm.card_type === 'hourly'" label="核销方式">
          <el-radio-group v-model="issueForm.allow_multi_use">
            <el-radio :value="false">一次性核销</el-radio>
            <el-radio :value="true">可分次按实扣减</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="有效天数">
          <el-input-number v-model="issueForm.valid_days" :min="1" placeholder="留空按默认" style="width:100%" />
          <div class="quick-chips">
            <button v-for="d in [7, 30, 90, 180]" :key="d" type="button" :class="{ active: issueForm.valid_days === d }" @click="issueForm.valid_days = d">{{ d }}天</button>
            <button type="button" :class="{ active: issueForm.valid_days == null }" @click="issueForm.valid_days = null">默认</button>
          </div>
          <div class="hint">可选，从今日起算的卡面有效期天数；留空时单日天卡默认 90 天，其余按默认规则</div>
        </el-form-item>
        <el-form-item label="卡名称"><el-input v-model="issueForm.card_name" placeholder="可选" /></el-form-item>
        <el-form-item label="备注"><el-input v-model="issueForm.remark" placeholder="可选" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="issueVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitIssue">发放</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="editVisible" title="期限卡运维" width="520px">
      <el-form :model="editForm" label-width="110px">
        <el-form-item label="卡名称"><el-input :model-value="editRow?.card_name" disabled /></el-form-item>
        <el-form-item label="卡类型">
          <el-select v-model="editForm.card_type" style="width:100%">
            <el-option v-for="t in cardTypes" :key="t.value" :label="t.label" :value="t.value" />
          </el-select>
          <div class="hint">映射发错类型时可在此纠正（如 day_pass 误发 → 改成季卡）</div>
        </el-form-item>
        <el-form-item label="连约天数">
          <el-input-number v-model="editForm.total_sessions" :min="0" style="width:100%" />
          <div class="hint">周/月/季卡一次须约满的天数，季卡一般填 90</div>
        </el-form-item>
        <el-form-item label="延长天数">
          <el-input-number v-model="editForm.extend_days" :min="0" style="width:100%" />
          <div class="quick-chips">
            <button v-for="d in [1, 7, 30, 90]" :key="d" type="button" :class="{ active: editForm.extend_days === d }" @click="editForm.extend_days = d">+{{ d }}天</button>
          </div>
          <div class="hint">续费用：卡面截止日期 +N；天/周/月/季卡的「连续约满天数」同步 +N</div>
        </el-form-item>
        <el-form-item v-if="editForm.card_type === 'hourly'" label="剩余小时">
          <el-input-number v-model="editForm.remaining_hours" :min="0" :step="0.5" :precision="1" style="width:100%" />
        </el-form-item>
        <el-form-item v-if="editForm.card_type === 'hourly'" label="总小时">
          <el-input-number v-model="editForm.total_hours" :min="0" :step="0.5" :precision="1" style="width:100%" />
        </el-form-item>
        <el-form-item v-if="editForm.card_type === 'hourly'" label="核销方式">
          <el-radio-group v-model="editForm.allow_multi_use">
            <el-radio :value="false">一次性核销</el-radio>
            <el-radio :value="true">可分次按实扣减</el-radio>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="editForm.card_type === 'session'" label="剩余次数">
          <el-input-number v-model="editForm.remaining_sessions" :min="0" style="width:100%" />
        </el-form-item>
        <el-form-item label="备注"><el-input v-model="editForm.remark" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitEdit">保存</el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<script setup lang="ts">
import { useIsMobile } from '../composables/useIsMobile'
const isMobile = useIsMobile()
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { onWorkingStoreChange, resolveFilterStoreId, workingStoreParams } from '../utils/workingStore'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import http from '../api/http'
import { copyText } from '../utils/clipboard'
import { parsePageResult } from '../utils/pageData'
import { openUserDrawer } from '../utils/userDrawer'

const list = ref<any[]>([])
const loading = ref(false)
const submitting = ref(false)
const page = ref(1)
const total = ref(0)
const keyword = ref('')
const cardType = ref<string | null>(null)
const statusFilter = ref<string | null>(null)
const stores = ref<any[]>([])
const userOptions = ref<any[]>([])
const userSearching = ref(false)

const issueVisible = ref(false)
const editVisible = ref(false)
const editRow = ref<any>(null)
const issueForm = reactive({
  user_id: null as number | null,
  store_id: null as number | null,
  card_type: 'hourly',
  reward_value: 4,
  valid_days: null as number | null,
  allow_multi_use: false,
  card_name: '',
  remark: '',
})
const editForm = reactive({
  card_type: 'daily',
  total_sessions: null as number | null,
  extend_days: 0,
  remaining_hours: null as number | null,
  total_hours: null as number | null,
  allow_multi_use: false,
  remaining_sessions: null as number | null,
  remark: '',
})

const cardTypes = [
  { value: 'hourly', label: '小时卡' },
  { value: 'daily', label: '天卡' },
  { value: 'weekly', label: '周卡' },
  { value: 'monthly', label: '月卡' },
  { value: 'quarterly', label: '季卡' },
  { value: 'session', label: '次卡' },
  { value: 'night_monthly', label: '夜读月卡' },
]

const cardTypeMap: Record<string, string> = Object.fromEntries(cardTypes.map((t) => [t.value, t.label]))
const sourceMap: Record<string, string> = {
  purchase: '微信购卡',
  meituan: '美团/点评团购',
  douyin: '抖音团购',
  admin: '门店发放',
  gift: '赠送',
}

function cardTypeLabel(v: string) { return cardTypeMap[v] || v }
function sourceLabel(v: string) { return sourceMap[v] || v }

function formatValidityRange(row: any) {
  if (row.start_date && row.end_date) return `${row.start_date} ~ ${row.end_date}`
  if (row.end_date) return `至 ${row.end_date}`
  if (row.start_date) return `${row.start_date} 起`
  return '-'
}

function validityHint(row: any) {
  const remain = row.validity_days_remaining
  if (remain == null) return ''
  if (remain < 0) return '已过期'
  if (remain === 0) return '今日到期'
  if (remain <= 7) return `剩 ${remain} 天`
  if (row.end_date) return `效期至 ${row.end_date}`
  return ''
}

const route = useRoute()

function formatDateTime(v?: string | null) {
  if (!v) return '-'
  return String(v).replace('T', ' ').slice(0, 16)
}

function cardRowClass({ row }: { row: any }) {
  if (row.status !== 1) return 'row-muted'
  const remain = row.validity_days_remaining
  if (remain != null && remain >= 0 && remain <= 3) return 'row-urgent'
  return ''
}

async function loadStores() {
  try {
    const res = await http.get('/admin/stores')
    stores.value = res.data || []
  } catch {
    stores.value = []
  }
}

async function searchUsers(q: string) {
  userSearching.value = true
  try {
    const res = await http.get('/admin/users', {
      params: { keyword: (q || '').trim() || undefined, page: 1, page_size: 20 },
    })
    const parsed = parsePageResult(res)
    userOptions.value = parsed.items || []
  } catch {
    userOptions.value = []
  } finally {
    userSearching.value = false
  }
}

async function load() {
  loading.value = true
  try {
    const params: Record<string, unknown> = {
      page: page.value,
      page_size: 20,
      ...workingStoreParams(),
    }
    if (keyword.value.trim()) params.keyword = keyword.value.trim()
    if (cardType.value) params.card_type = cardType.value
    if (statusFilter.value === 'active') params.status = 1
    else if (statusFilter.value === 'inactive') params.status = 0
    else if (statusFilter.value === 'expiring') params.expiring_days = 7
    const res = await http.get('/admin/period-cards', { params })
    const pageData = parsePageResult(res)
    list.value = pageData.items
    total.value = pageData.total
  } catch (e: any) {
    list.value = []
    total.value = 0
    ElMessage.error(e?.message || '加载失败，请到「系统状态」执行数据库结构检查')
  } finally {
    loading.value = false
  }
}

function search() { page.value = 1; load() }

function resetFilters() {
  keyword.value = ''
  cardType.value = null
  statusFilter.value = null
  page.value = 1
  load()
}

function openIssue(preselectUserId?: number) {
  const targetUid = typeof preselectUserId === 'number' && preselectUserId > 0
    ? preselectUserId
    : (/^\d+$/.test(keyword.value.trim()) ? Number(keyword.value.trim()) : null)
  issueForm.user_id = targetUid
  issueForm.store_id = resolveFilterStoreId() || (stores.value.length === 1 ? stores.value[0].id : null)
  issueForm.valid_days = null
  issueVisible.value = true
  if (!stores.value.length) void loadStores()
  void searchUsers(targetUid ? String(targetUid) : '')
}

async function submitIssue() {
  if (!issueForm.user_id) {
    ElMessage.warning('请选择学员')
    return
  }
  submitting.value = true
  try {
    const res = await http.post('/admin/period-cards', {
      user_id: issueForm.user_id,
      store_id: issueForm.store_id || undefined,
      card_type: issueForm.card_type,
      reward_value: issueForm.reward_value,
      valid_days: issueForm.valid_days || undefined,
      card_name: issueForm.card_name || undefined,
      remark: issueForm.remark || undefined,
      allow_multi_use: issueForm.card_type === 'hourly' ? issueForm.allow_multi_use : undefined,
    })
    ElMessage.success(res.message || '已发放')
    issueVisible.value = false
    load()
  } finally {
    submitting.value = false
  }
}

function openEdit(row: any) {
  editRow.value = row
  editForm.card_type = row.card_type || 'daily'
  editForm.total_sessions = row.total_sessions ?? row.period_pass_days ?? null
  editForm.extend_days = 0
  editForm.remaining_hours = row.remaining_hours
  editForm.total_hours = row.total_hours
  editForm.allow_multi_use = !!row.allow_multi_use
  editForm.remaining_sessions = row.remaining_sessions
  editForm.remark = row.remark || ''
  editVisible.value = true
}

async function submitEdit() {
  if (!editRow.value) return
  submitting.value = true
  try {
    const body: Record<string, unknown> = {
      remark: editForm.remark,
      card_type: editForm.card_type,
    }
    if (editForm.extend_days > 0) body.extend_days = editForm.extend_days
    if (editForm.remaining_hours != null) body.remaining_hours = editForm.remaining_hours
    if (editForm.total_hours != null) body.total_hours = editForm.total_hours
    if (editForm.card_type === 'hourly') body.allow_multi_use = editForm.allow_multi_use
    if (editForm.remaining_sessions != null) body.remaining_sessions = editForm.remaining_sessions
    if (editForm.total_sessions != null) body.total_sessions = editForm.total_sessions
    const res = await http.patch(`/admin/period-cards/${editRow.value.id}`, body)
    ElMessage.success(res.message || '已更新')
    editVisible.value = false
    load()
  } finally {
    submitting.value = false
  }
}

async function revoke(row: any) {
  await ElMessageBox.confirm(`确定作废「${row.card_name}」吗？`, '作废期限卡', { type: 'warning' })
  await http.patch(`/admin/period-cards/${row.id}`, { status: 0, remark: '管理员作废' })
  ElMessage.success('已作废')
  load()
}

let offWorkingStore: (() => void) | undefined
onMounted(async () => {
  const qUser = route.query.userId || route.query.user_id
  if (qUser) keyword.value = String(qUser)
  if (route.query.expiring === '1' || route.query.expiring_days) {
    statusFilter.value = 'expiring'
  }
  await loadStores()
  load()
  if (route.query.issue === '1') {
    openIssue(qUser ? Number(qUser) : undefined)
  }
  offWorkingStore = onWorkingStoreChange(() => { page.value = 1; load() })
})
onUnmounted(() => offWorkingStore?.())
</script>

<style scoped>
.header-row { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
.right { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.sub { font-size: 12px; color: #999; }
.user-link {
  border: 0; background: transparent; padding: 0; color: #409eff; font-weight: 500;
  cursor: pointer; font-size: inherit; text-align: left;
}
.user-link:hover { text-decoration: underline; }
.copy-inline { cursor: pointer; }
.copy-inline:hover { color: #409eff; text-decoration: underline; }
.quick-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.quick-chips button {
  border: 1px solid #dcdfe6; background: #fff; color: #606266;
  border-radius: 999px; padding: 2px 10px; font-size: 12px; cursor: pointer;
}
.quick-chips button.active, .quick-chips button:hover {
  border-color: #14161a; background: #14161a; color: #ffd000;
}
:deep(.row-urgent td) { background: #fef2f2 !important; }
:deep(.row-muted td) { opacity: 0.58; }
.pager { margin-top: 16px; display: flex; justify-content: flex-end; }
.hint { font-size: 12px; color: #999; margin-top: 4px; }
.m-card-list { display: flex; flex-direction: column; gap: 10px; }
.m-card { border: 1px solid #ebeef5; border-radius: 10px; padding: 12px; background: #fff; }
.m-card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 8px; }
.m-card-title { font-size: 14px; font-weight: 600; color: #303133; }
.m-card-sub { font-size: 12px; color: #909399; margin-top: 2px; }
.m-card-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 10px; font-size: 12px; }
.m-card-field { display: flex; flex-direction: column; gap: 2px; }
.m-card-field.full { grid-column: 1 / -1; }
.m-card-field .k { color: #909399; }
.m-card-field .v { color: #303133; }
.m-card-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 10px; padding-top: 8px; border-top: 1px solid #f2f3f5; }
.m-empty { text-align: center; padding: 32px 0; color: #909399; font-size: 13px; }
</style>
