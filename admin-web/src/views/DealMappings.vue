<template>
  <el-card>
    <template #header>
      <div class="header-row">
        <span>团购映射</span>
        <div class="actions">
          <el-select v-model="filterStoreSelect" style="width: 180px; margin-right: 8px" :disabled="!isHq" @change="load">
            <el-option v-if="isHq" label="全部门店" :value="0" />
            <el-option v-for="s in stores" :key="s.id" :label="s.name" :value="s.id" />
          </el-select>
          <el-button @click="importTemplates">一键导入模板</el-button>
          <el-button type="primary" @click="openAdd()">新增映射</el-button>
        </div>
      </div>
    </template>

    <el-tabs v-model="platformTab" @tab-change="load">
      <el-tab-pane label="美团" name="1" />
      <el-tab-pane label="抖音" name="2" />
    </el-tabs>

    <el-alert
      v-if="pendingList.length"
      type="warning"
      :closable="false"
      show-icon
      title="有待配置的团购"
      :description="`共 ${pendingList.length} 条：用户兑换时验券成功但缺映射，券未被核销，配置后让用户重试即可。`"
      class="pending-alert"
    />

    <el-table v-if="pendingList.length" :data="pendingList" stripe class="pending-table">
      <el-table-column prop="deal_id" label="Deal ID" width="130" />
      <el-table-column prop="deal_name" label="团购名称" min-width="180" />
      <el-table-column label="建议权益" width="160">
        <template #default="{ row }">
          {{ row.suggested_reward_type }} / {{ row.suggested_reward_value }}
        </template>
      </el-table-column>
      <el-table-column prop="hit_count" label="触发次数" width="90" />
      <el-table-column prop="last_coupon_code" label="最近券码" width="140" />
      <el-table-column label="操作" width="160" :fixed="isMobile ? false : 'right'">
        <template #default="{ row }">
          <el-button type="primary" link @click="openResolve(row)">一键配置</el-button>
          <el-button type="info" link @click="dismiss(row)">忽略</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-divider v-if="pendingList.length" />

    <el-table :data="list" v-loading="loading" stripe>
      <el-table-column prop="deal_id" label="Deal ID" width="130" />
      <el-table-column prop="deal_name" label="商品名称" min-width="180" />
      <el-table-column label="适用门店" width="170">
        <template #default="{ row }">
          <el-tag v-if="!row.store_id" type="success" size="small">全门店通用</el-tag>
          <span v-else>{{ row.store_name || storeNameById(row.store_id) }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="reward_type" label="权益类型" width="120" />
      <el-table-column prop="reward_value" label="数值" width="80" />
      <el-table-column label="限兑" width="100">
        <template #default="{ row }">
          <el-tag v-if="row.limit_per_user > 0" type="warning" size="small">每人{{ row.limit_per_user }}次</el-tag>
          <span v-else class="muted">不限</span>
        </template>
      </el-table-column>
      <el-table-column prop="is_active" label="状态" width="80">
        <template #default="{ row }">
          <el-tag :type="row.is_active ? 'success' : 'info'">{{ row.is_active ? '启用' : '停用' }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="180" :fixed="isMobile ? false : 'right'">
        <template #default="{ row }">
          <template v-if="isHq || row.store_id">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button link type="primary" @click="toggleLimit(row)">
              {{ row.limit_per_user > 0 ? '取消限兑' : '设限兑1次' }}
            </el-button>
          </template>
          <span v-else class="muted">总部维护</span>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="showAdd" :title="dialogTitle" width="480px">
      <el-form :model="form" label-width="100px">
        <el-form-item label="适用门店">
          <el-select v-model="form.store_id" style="width:100%" :disabled="!isHq">
            <el-option v-if="isHq" label="全门店通用（多店共享团购推荐）" :value="0" />
            <el-option v-for="s in stores" :key="s.id" :label="s.name" :value="s.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="Deal ID"><el-input v-model="form.deal_id" :disabled="!!resolveId || !!editId" /></el-form-item>
        <el-form-item label="商品名称"><el-input v-model="form.deal_name" /></el-form-item>
        <el-form-item label="权益类型">
          <el-select v-model="form.reward_type" style="width:100%">
            <el-option v-for="t in rewardTypes" :key="t" :label="t" :value="t" />
          </el-select>
        </el-form-item>
        <el-form-item label="数值"><el-input-number v-model="form.reward_value" :min="1" /></el-form-item>
        <el-form-item label="每人限兑">
          <el-switch v-model="form.limit_once" active-text="限1次" inactive-text="不限" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showAdd = false">取消</el-button>
        <el-button type="primary" @click="submit">保存</el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<script setup lang="ts">
import { useIsMobile } from '../composables/useIsMobile'
const isMobile = useIsMobile()
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import http from '../api/http'
import { useFilterStoreId } from '../composables/useWorkingStore'
import { isHqAdmin } from '../utils/adminAuth'

const list = ref<any[]>([])
const pendingList = ref<any[]>([])
const stores = ref<any[]>([])
const filterStoreId = ref<number | null>(null)
const platformTab = ref('1')
const loading = ref(false)
const showAdd = ref(false)
const resolveId = ref<number | null>(null)
const editId = ref<number | null>(null)
const rewardTypes = ['hours', 'day_pass', 'week_pass', 'month_pass', 'quarter_pass', 'night_monthly', 'session']
const isHq = computed(() => isHqAdmin())
const form = reactive({
  deal_id: '',
  deal_name: '',
  reward_type: 'hours',
  reward_value: 4,
  store_id: 0,
  platform: 1,
  limit_once: false,
})

const filterStoreSelect = computed({
  get: () => filterStoreId.value ?? 0,
  set: (v: number) => {
    filterStoreId.value = v && v > 0 ? v : null
  },
})

const dialogTitle = computed(() => {
  if (editId.value) return '编辑团购映射'
  if (resolveId.value) return '配置待处理团购'
  return '新增团购映射'
})
const currentPlatform = computed(() => Number(platformTab.value))

function storeNameById(id?: number | null) {
  if (!id) return '全门店通用'
  const hit = stores.value.find((s) => Number(s.id) === Number(id))
  return hit ? hit.name : `门店#${id}`
}

function defaultFormStoreId() {
  if (filterStoreId.value) return filterStoreId.value
  return isHq.value ? 0 : (stores.value[0]?.id ?? 0)
}

function nameLooksLimited(name: string) {
  const n = name || ''
  return n.includes('限购') || n.includes('新客') || (n.includes('暑期') && n.includes('双月'))
}

async function load() {
  loading.value = true
  form.platform = currentPlatform.value
  form.store_id = defaultFormStoreId()
  try {
    const [mappings, pending] = await Promise.all([
      http.get('/admin/deal-mappings', {
        params: { platform: currentPlatform.value, store_id: filterStoreId.value || undefined },
      }),
      http.get('/admin/deal-mappings/pending', { params: { platform: currentPlatform.value } }),
    ])
    list.value = mappings.data
    pendingList.value = pending.data
  } finally {
    loading.value = false
  }
}

async function importTemplates() {
  const targetStoreId = filterStoreId.value
  if (!targetStoreId) {
    ElMessage.warning('请先选择具体门店后再导入模板')
    return
  }
  await ElMessageBox.confirm(
    `将把标准模板导入到「${storeNameById(targetStoreId)}」（${platformTab.value === '1' ? '美团' : '抖音'}），已存在的 Deal ID 将跳过。`,
    '导入模板',
    { type: 'info' },
  )
  const res = await http.post('/admin/deal-mappings/import-templates', {
    store_id: targetStoreId,
    platform: currentPlatform.value,
    overwrite: false,
  })
  ElMessage.success(`导入完成：新增 ${res.data.added}，跳过 ${res.data.skipped}`)
  load()
}

function openAdd() {
  resolveId.value = null
  editId.value = null
  form.deal_id = ''
  form.deal_name = ''
  form.reward_type = 'hours'
  form.reward_value = 4
  form.store_id = defaultFormStoreId()
  form.limit_once = false
  form.platform = currentPlatform.value
  showAdd.value = true
}

function openEdit(row: any) {
  resolveId.value = null
  editId.value = row.id
  form.deal_id = row.deal_id
  form.deal_name = row.deal_name || ''
  form.reward_type = row.reward_type || 'day_pass'
  form.reward_value = row.reward_value || 1
  form.store_id = row.store_id ?? 0
  form.limit_once = Number(row.limit_per_user || 0) > 0
  form.platform = currentPlatform.value
  showAdd.value = true
}

function openResolve(row: any) {
  editId.value = null
  resolveId.value = row.id
  form.deal_id = row.deal_id
  form.deal_name = row.deal_name || ''
  form.reward_type = row.suggested_reward_type || 'day_pass'
  form.reward_value = row.suggested_reward_value || 1
  form.store_id = defaultFormStoreId()
  form.limit_once = nameLooksLimited(row.deal_name || '')
  form.platform = currentPlatform.value
  showAdd.value = true
}

async function submit() {
  const limit_per_user = form.limit_once ? 1 : 0
  const submitStoreId = form.store_id ? Number(form.store_id) : null
  if (editId.value) {
    await http.put(`/admin/deal-mappings/${editId.value}`, {
      store_id: submitStoreId,
      deal_name: form.deal_name,
      reward_type: form.reward_type,
      reward_value: form.reward_value,
      limit_per_user,
    })
    ElMessage.success('映射已更新（已发卡需在期限卡里单独改类型）')
  } else if (resolveId.value) {
    await http.post(`/admin/deal-mappings/pending/${resolveId.value}/resolve`, {
      store_id: submitStoreId,
      deal_name: form.deal_name,
      reward_type: form.reward_type,
      reward_value: form.reward_value,
      limit_per_user,
    })
    ElMessage.success('已配置，可让用户重新兑换')
  } else {
    await http.post('/admin/deal-mappings', {
      ...form,
      store_id: submitStoreId,
      platform: currentPlatform.value,
      limit_per_user,
    })
    ElMessage.success('已添加')
  }
  showAdd.value = false
  resolveId.value = null
  editId.value = null
  load()
}

async function toggleLimit(row: any) {
  const next = row.limit_per_user > 0 ? 0 : 1
  await http.put(`/admin/deal-mappings/${row.id}/limit`, null, { params: { limit_per_user: next } })
  ElMessage.success(next ? '已设为每人限兑1次' : '已取消限兑')
  load()
}

async function dismiss(row: any) {
  await http.post(`/admin/deal-mappings/pending/${row.id}/dismiss`)
  ElMessage.success('已忽略')
  load()
}

useFilterStoreId(filterStoreId, load)

onMounted(async () => {
  const res = await http.get('/admin/stores')
  stores.value = res.data
  if (!isHq.value && !filterStoreId.value && stores.value.length) {
    filterStoreId.value = stores.value[0].id
  }
  load()
})
</script>

<style scoped>
.header-row { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
.actions { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.pending-alert { margin-bottom: 16px; }
.pending-table { margin-bottom: 8px; }
.muted { color: #999; font-size: 13px; }
</style>
