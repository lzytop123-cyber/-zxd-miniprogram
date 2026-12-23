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
          <el-button type="primary" plain :loading="syncing" @click="syncDeals">从云飞拉取团购</el-button>
          <el-button @click="importTemplates">一键导入模板</el-button>
          <el-button type="primary" @click="openAdd()">手动新建</el-button>
        </div>
      </div>
    </template>

    <el-tabs v-model="platformTab" @tab-change="load">
      <el-tab-pane label="美团" name="1" />
      <el-tab-pane label="抖音" name="2" />
    </el-tabs>

    <template v-if="pendingList.length">
      <div class="section-head">
        <div>
          <strong>还没设置的团购（{{ pendingList.length }}）</strong>
          <div class="muted">
            选好发什么卡并保存，以后顾客兑换就会直接核销发卡，还没开售的团购也能提前设置。没设置的团购先不核销券，保存后，正在等待的券会自动兑换。
          </div>
        </div>
        <el-button type="primary" :disabled="!pendingSelection.length" :loading="confirming" @click="confirmPending(pendingSelection)">
          保存选中（{{ pendingSelection.length }}）
        </el-button>
      </div>
      <el-table :data="pendingList" row-key="id" stripe class="pending-table" @selection-change="pendingSelection = $event">
        <el-table-column type="selection" width="44" />
        <el-table-column label="团购" min-width="220">
          <template #default="{ row }">
            <div>{{ row.deal_name || '（平台没有返回名称）' }}</div>
            <div class="muted">
              <template v-if="row.price != null">¥{{ row.price }} · </template>{{ row.store_names.join('、') }}
            </div>
            <div class="muted">ID {{ row.deal_id }}</div>
          </template>
        </el-table-column>
        <el-table-column label="发什么卡" width="290">
          <template #default="{ row }">
            <div class="reward-edit">
              <el-select v-model="row.reward_type" placeholder="请选择" style="width: 122px">
                <el-option v-for="(t, key) in rewardTypes" :key="key" :label="t.label" :value="key" />
              </el-select>
              <el-input-number v-model="row.reward_value" :min="1" :precision="0" controls-position="right" style="width: 96px" />
              <span>{{ rewardTypes[row.reward_type]?.unit }}</span>
            </div>
            <div class="source">
              <el-tag v-if="row.suggestion_from === 'existing'" type="success" size="small">沿用现有配置</el-tag>
              <el-tag v-else-if="row.suggestion_from === 'name'" type="warning" size="small">按名称识别，请核对</el-tag>
              <el-tag v-else-if="!row.reward_type || !row.reward_value" type="danger" size="small">名称里认不出，请填写</el-tag>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="每人限 1 次" width="100">
          <template #default="{ row }"><el-switch v-model="row.limit_once" /></template>
        </el-table-column>
        <el-table-column v-if="isHq" label="适用门店" width="190">
          <template #default="{ row }">
            <el-select v-model="row.store_id">
              <el-option label="全门店通用" :value="0" />
              <el-option v-for="s in stores" :key="s.id" :label="s.name" :value="s.id" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="等待兑换" width="90">
          <template #default="{ row }">
            <el-tag v-if="row.waiting_count" type="danger" size="small">{{ row.waiting_count }} 张券</el-tag>
            <span v-else class="muted">无</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="120" :fixed="isMobile ? false : 'right'">
          <template #default="{ row }">
            <el-button type="primary" link @click="confirmPending([row])">保存</el-button>
            <el-button type="info" link @click="dismiss(row)">忽略</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-divider />
    </template>

    <div class="section-head">
      <div>
        <strong>已建好的团购（{{ list.length }}）</strong>
        <div v-if="uncheckedCount" class="muted">
          有 {{ uncheckedCount }} 条没有核对过，可能是以前按名称自动生成的。现在仍能正常兑换，请核对天数后点“核对无误”。
        </div>
      </div>
      <div v-if="uncheckedCount" class="actions">
        <el-checkbox v-model="onlyUnchecked">只看未核对</el-checkbox>
        <el-button :disabled="!mappingSelection.length" @click="confirmMappings">核对无误（{{ mappingSelection.length }}）</el-button>
      </div>
    </div>
    <el-table :data="shownList" v-loading="loading" row-key="id" stripe @selection-change="mappingSelection = $event">
      <el-table-column v-if="uncheckedCount" type="selection" width="44" :selectable="canConfirm" />
      <el-table-column label="团购" min-width="220">
        <template #default="{ row }">
          <div>{{ row.deal_name || '（没有名称）' }}</div>
          <div class="muted">ID {{ row.deal_id }}</div>
        </template>
      </el-table-column>
      <el-table-column label="适用门店" width="170">
        <template #default="{ row }">
          <el-tag v-if="!row.store_id" type="success" size="small">全门店通用</el-tag>
          <span v-else>{{ row.store_name || storeNameById(row.store_id) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="发什么卡" width="190">
        <template #default="{ row }">
          <div>{{ rewardText(row.reward_type, row.reward_value) }}</div>
          <el-tag v-if="row.name_hint" type="warning" size="small">
            名称像是 {{ rewardText(row.name_hint.reward_type, row.name_hint.reward_value) }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="限兑" width="100">
        <template #default="{ row }">
          <el-tag v-if="row.limit_per_user > 0" type="warning" size="small">每人{{ row.limit_per_user }}次</el-tag>
          <span v-else class="muted">不限</span>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="130">
        <template #default="{ row }">
          <el-tag :type="row.is_active ? 'success' : 'info'" size="small">{{ row.is_active ? '启用' : '停用' }}</el-tag>
          <el-tag v-if="!row.confirmed" type="warning" size="small" class="tag-gap">未核对</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="160" :fixed="isMobile ? false : 'right'">
        <template #default="{ row }">
          <template v-if="isHq || row.store_id">
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button v-if="row.confirmed" link type="primary" @click="toggleLimit(row)">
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
        <el-form-item label="团购 ID">
          <el-input v-model="form.deal_id" :disabled="!!editId" />
          <div v-if="!editId" class="muted">
            <template v-if="currentPlatform === 2">在抖音来客的“商品管理”里复制商品 ID。</template>
            <template v-else>门店填了云飞门店 ID 的，点“从云飞拉取团购”直接设置更省事，不用查 ID。</template>
          </div>
        </el-form-item>
        <el-form-item label="团购名称">
          <el-input v-model="form.deal_name" placeholder="照着平台上的名称填" />
        </el-form-item>
        <el-form-item label="发什么卡">
          <div class="reward-edit">
            <el-select v-model="form.reward_type" style="width: 140px">
              <el-option v-for="(t, key) in rewardTypes" :key="key" :label="t.label" :value="key" />
            </el-select>
            <el-input-number v-model="form.reward_value" :min="1" :precision="0" style="width: 116px" />
            <span>{{ rewardTypes[form.reward_type]?.unit }}</span>
          </div>
        </el-form-item>
        <el-form-item label="每人限兑">
          <el-switch v-model="form.limit_once" active-text="限1次" inactive-text="不限" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showAdd = false">取消</el-button>
        <el-button v-if="!editId" :loading="saving" @click="submit(true)">保存并再建一个</el-button>
        <el-button type="primary" :loading="saving" @click="submit(false)">保存</el-button>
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
const syncing = ref(false)
const saving = ref(false)
const confirming = ref(false)
const editId = ref<number | null>(null)
const pendingSelection = ref<any[]>([])
const mappingSelection = ref<any[]>([])
const onlyUnchecked = ref(false)
const rewardTypes: Record<string, { label: string; unit: string }> = {
  hours: { label: '小时卡', unit: '小时' },
  day_pass: { label: '日卡', unit: '天' },
  week_pass: { label: '周卡', unit: '天' },
  month_pass: { label: '月卡', unit: '天' },
  quarter_pass: { label: '季卡', unit: '天' },
  night_monthly: { label: '晚自习月卡', unit: '天' },
  session: { label: '次卡', unit: '次' },
}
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

const dialogTitle = computed(() => (editId.value ? '编辑团购' : `手动新建${currentPlatform.value === 2 ? '抖音' : '美团'}团购`))
const uncheckedCount = computed(() => list.value.filter((r) => !r.confirmed).length)
const shownList = computed(() =>
  onlyUnchecked.value && uncheckedCount.value ? list.value.filter((r) => !r.confirmed) : list.value,
)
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

function rewardText(type: string, value?: number | null) {
  const t = rewardTypes[type]
  return t ? `${t.label} · ${value || 1} ${t.unit}` : type
}

function canConfirm(row: any) {
  return !row.confirmed && (isHq.value || !!row.store_id)
}

function showError(e: any, fallback: string) {
  ElMessage.error(e?.response?.data?.detail || e?.message || fallback)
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
      http.get('/admin/deal-mappings/pending', {
        params: { platform: currentPlatform.value, store_id: filterStoreId.value || undefined },
      }),
    ])
    list.value = mappings.data
    pendingList.value = pending.data.map((r: any) => ({
      ...r,
      reward_type: r.suggested_reward_type,
      reward_value: r.suggested_reward_value ?? undefined,
      limit_once: r.suggested_limit > 0,
      store_id: r.suggested_store_id ?? 0,
    }))
  } finally {
    loading.value = false
  }
}

async function syncDeals() {
  syncing.value = true
  try {
    // 云飞第一次读取一家店约需 10 多秒
    const res = await http.post('/admin/deal-mappings/sync', { store_id: filterStoreId.value }, { timeout: 85000 })
    const lines = res.data.map((r: any) => {
      const label = `${r.store_name}（${r.platform === 2 ? '抖音' : '美团'}）`
      if (r.error) return `${label}：${r.error}`
      const todo = r.pending ? `，还有 ${r.pending} 个没设置` : '，都已设置'
      return `${label}：在售和待开售 ${r.on_sale} 个${todo}`
    })
    await load()
    await ElMessageBox.alert(lines.join('\n'), '拉取结果', { customStyle: { whiteSpace: 'pre-line' } }).catch(() => {})
  } catch (e) {
    showError(e, '拉取失败')
  } finally {
    syncing.value = false
  }
}

async function confirmPending(rows: any[]) {
  const missing = rows.find((r) => !r.reward_type || !r.reward_value)
  if (missing) {
    ElMessage.warning(`请先填写“${missing.deal_name || missing.deal_id}”发什么卡`)
    return
  }
  confirming.value = true
  let done = 0
  try {
    for (const row of rows) {
      await http.post(`/admin/deal-mappings/pending/${row.id}/resolve`, {
        store_id: row.store_id || null,
        reward_type: row.reward_type,
        reward_value: row.reward_value,
        limit_per_user: row.limit_once ? Math.max(row.suggested_limit, 1) : 0,
      })
      done += 1
    }
    const waiting = rows.reduce((sum, r) => sum + r.waiting_count, 0)
    ElMessage.success(waiting ? `已设置 ${done} 个，等待中的 ${waiting} 张券正在自动兑换` : `已设置 ${done} 个`)
  } catch (e) {
    showError(e, '保存失败')
  } finally {
    confirming.value = false
    load()
  }
}

async function confirmMappings() {
  try {
    const res = await http.post('/admin/deal-mappings/confirm', { ids: mappingSelection.value.map((r) => r.id) })
    ElMessage.success(res.message)
  } catch (e) {
    showError(e, '操作失败')
  }
  load()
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

async function submit(another: boolean) {
  if (!editId.value && !form.deal_id.trim()) {
    ElMessage.warning('请填写团购 ID')
    return
  }
  if (!form.reward_value) {
    ElMessage.warning('请填写天数、小时数或次数')
    return
  }
  const body = {
    store_id: form.store_id ? Number(form.store_id) : null,
    deal_name: form.deal_name.trim(),
    reward_type: form.reward_type,
    reward_value: form.reward_value,
    limit_per_user: form.limit_once ? 1 : 0,
  }
  saving.value = true
  try {
    if (editId.value) {
      await http.put(`/admin/deal-mappings/${editId.value}`, body)
      ElMessage.success('已保存（已发的卡要在期限卡里单独改）')
    } else {
      await http.post('/admin/deal-mappings', { ...body, deal_id: form.deal_id.trim(), platform: currentPlatform.value })
      ElMessage.success('已建好，顾客兑换时会直接核销发卡')
    }
  } catch (e) {
    showError(e, '保存失败')
    return
  } finally {
    saving.value = false
  }
  if (another) {
    form.deal_id = ''
    form.deal_name = ''
  } else {
    showAdd.value = false
    editId.value = null
  }
  load()
}

async function toggleLimit(row: any) {
  const next = row.limit_per_user > 0 ? 0 : 1
  await http.put(`/admin/deal-mappings/${row.id}/limit`, null, { params: { limit_per_user: next } })
  ElMessage.success(next ? '已设为每人限兑1次' : '已取消限兑')
  load()
}

async function dismiss(row: any) {
  if (row.waiting_count) {
    const ok = await ElMessageBox.confirm(
      `有 ${row.waiting_count} 张券正在等待兑换。忽略后这些券不会自动兑换，也不会被核销。`,
      '忽略这个团购',
      { type: 'warning', confirmButtonText: '忽略' },
    ).catch(() => null)
    if (!ok) return
  }
  await http.post(`/admin/deal-mappings/pending/${row.id}/dismiss`, null, {
    params: { store_id: filterStoreId.value || undefined },
  })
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
.section-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
.pending-table { margin-bottom: 8px; }
.reward-edit { display: flex; align-items: center; gap: 8px; }
.reward-edit > span { white-space: nowrap; }
.source { margin-top: 6px; }
.tag-gap { margin-left: 6px; }
.muted { color: #999; font-size: 13px; }
</style>
