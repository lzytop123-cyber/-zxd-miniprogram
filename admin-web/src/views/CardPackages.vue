<template>
  <el-card>
    <template #header>
      <div class="header-row">
        <div class="left">
          <span>小程序套餐</span>
          <el-select v-model="storeId" style="width: 200px; margin-left: 12px" @change="load">
            <el-option v-for="s in stores" :key="s.id" :label="s.name" :value="s.id" />
          </el-select>
          <el-select v-model="typeFilter" clearable placeholder="全部卡型" style="width: 120px">
            <el-option v-for="opt in cardTypes" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
        </div>
        <div class="right-actions">
          <el-button @click="openTemplates">导入标准模板</el-button>
          <el-button v-if="isHq && stores.length > 1" @click="openCopy">复制到其他门店</el-button>
          <el-button type="primary" @click="openAdd">新增套餐</el-button>
        </div>
      </div>
    </template>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      class="page-tip"
      title="这里管理小程序「套餐选购」页直接售卖的卡套餐（支持 4 小时卡、50 小时卡、10/30 次卡、日/三天/周/月/季/夜读卡任意多档位）。预约页按小时单价与续时单价仍在「价格管理」中维护，互不干扰。"
    />

    <el-table :data="filteredList" v-loading="loading" stripe>
      <el-table-column label="套餐名称" min-width="190">
        <template #default="{ row }">
          <div class="pkg-name-cell">
            <span class="pkg-name-text">{{ row.name }}</span>
            <el-tag v-if="row.is_featured" size="small" type="success" effect="dark">主推</el-tag>
            <el-tag v-if="row.badge" size="small" type="warning" effect="plain">{{ row.badge }}</el-tag>
          </div>
          <div v-if="row.remark" class="sub-line">{{ row.remark }}</div>
        </template>
      </el-table-column>

      <el-table-column label="卡类型" width="100">
        <template #default="{ row }">
          <el-tag size="small" :type="typeTagStyle(row.card_type)">{{ row.card_type_label }}</el-tag>
        </template>
      </el-table-column>

      <el-table-column label="额度与核销规则" min-width="175">
        <template #default="{ row }">
          <div>{{ quotaSummary(row) }}</div>
          <div v-if="row.card_type === 'hourly'" class="sub-line">
            <el-tag size="small" :type="row.allow_multi_use ? 'success' : 'info'" effect="light">
              {{ row.allow_multi_use ? '可分次按实扣减' : '一次性核销' }}
            </el-tag>
          </div>
          <div v-else-if="row.card_type === 'night_monthly' && row.night_start" class="sub-line">
            时段 {{ row.night_start }}-{{ row.night_end || '23:30' }}
          </div>
        </template>
      </el-table-column>

      <el-table-column label="卡面效期" width="110">
        <template #default="{ row }">
          <span v-if="row.effective_valid_days">{{ row.effective_valid_days }} 天</span>
          <span v-else>-</span>
          <div v-if="row.valid_days == null && row.effective_valid_days" class="sub-line">系统默认</div>
        </template>
      </el-table-column>

      <el-table-column label="售价(元)" width="120">
        <template #default="{ row }">
          <div class="price-text">¥{{ formatMoney(row.price) }}</div>
          <div v-if="row.original_price != null && row.original_price > row.price" class="orig-price">
            原价 ¥{{ formatMoney(row.original_price) }}
          </div>
        </template>
      </el-table-column>

      <el-table-column prop="sort_order" label="排序" width="72" />

      <el-table-column label="主推卡" width="84">
        <template #default="{ row }">
          <el-switch
            :model-value="!!row.is_featured"
            :loading="featuringId === row.id"
            @change="(val: any) => toggleFeatured(row, !!val)"
          />
        </template>
      </el-table-column>

      <el-table-column label="上架状态" width="96">
        <template #default="{ row }">
          <el-switch
            :model-value="row.is_active === 1"
            :loading="togglingId === row.id"
            @change="(val: any) => toggleActive(row, !!val)"
          />
        </template>
      </el-table-column>

      <el-table-column label="操作" width="110" :fixed="isMobile ? false : 'right'">
        <template #default="{ row }">
          <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
          <el-button link type="danger" @click="removePackage(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <div v-if="!loading && !filteredList.length" class="empty-tip">
      当前门店暂无匹配套餐，可点击右上角「导入标准模板」快速生成 4 小时卡、50 小时卡等常用档位。
    </div>

    <!-- 新增/编辑弹窗 -->
    <el-dialog v-model="showDialog" :title="dialogTitle" :width="isMobile ? '94%' : '560px'">
      <el-form :model="form" label-width="108px">
        <el-form-item label="卡类型">
          <el-select v-model="form.card_type" style="width: 100%" @change="onCardTypeChange">
            <el-option v-for="opt in cardTypes" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
        </el-form-item>

        <el-form-item v-if="presetsForType.length && !editingId" label="快捷预设">
          <div class="preset-row">
            <el-button
              v-for="preset in presetsForType"
              :key="preset.label"
              size="small"
              plain
              @click="applyPreset(preset)"
            >{{ preset.label }}</el-button>
          </div>
        </el-form-item>

        <el-form-item label="套餐名称" required>
          <el-input v-model="form.name" placeholder="例如：4小时畅学卡 / 50小时分次卡 / 30次卡" maxlength="100" />
        </el-form-item>

        <el-form-item :label="quotaFieldLabel" required>
          <el-input-number v-model="form.quota_value" :min="1" :max="999" style="width: 100%" @change="onQuotaChange" />
          <div class="field-hint">{{ quotaFieldHint }}</div>
        </el-form-item>

        <el-form-item v-if="form.card_type === 'hourly'" label="核销方式">
          <el-radio-group v-model="form.allow_multi_use">
            <el-radio :value="false">一次性核销（约完即失效，适合 4h 等体验卡）</el-radio>
            <el-radio :value="true">可分次扣减（按实际预约时长扣减，适合 10h/50h 等）</el-radio>
          </el-radio-group>
        </el-form-item>

        <el-form-item label="卡面效期(天)">
          <el-input-number
            v-model="form.valid_days"
            :min="1"
            :max="1825"
            placeholder="留空按系统默认"
            style="width: 100%"
          />
          <div class="field-hint">购买后多少自然日内可预约使用。留空将按默认效期（当前建议 {{ suggestedValidDays }} 天）。</div>
        </el-form-item>

        <el-form-item label="售价(元)" required>
          <el-input-number v-model="form.price" :min="0" :precision="2" style="width: 100%" />
        </el-form-item>

        <el-form-item label="划线原价(元)">
          <el-input-number
            v-model="form.original_price"
            :min="0"
            :precision="2"
            placeholder="选填，仅用于展示优惠对比"
            style="width: 100%"
          />
        </el-form-item>

        <template v-if="form.card_type === 'night_monthly'">
          <el-form-item label="夜读开始">
            <el-input v-model="form.night_start" placeholder="留空按默认（如 18:00）" />
          </el-form-item>
          <el-form-item label="夜读结束">
            <el-input v-model="form.night_end" placeholder="留空按默认（如 23:30）" />
          </el-form-item>
        </template>

        <el-form-item label="角标标签">
          <el-input v-model="form.badge" placeholder="选填，如：新手推荐 / 可分次 / 热门" maxlength="40" />
        </el-form-item>

        <el-form-item label="使用说明">
          <el-input
            v-model="form.remark"
            type="textarea"
            :rows="2"
            placeholder="展示在小程序套餐卡片与详情页中"
            maxlength="200"
          />
        </el-form-item>

        <el-form-item label="排序">
          <el-input-number v-model="form.sort_order" :min="0" style="width: 100%" />
          <div class="field-hint">数值越小在小程序中排越前面（主推卡固定置顶）</div>
        </el-form-item>

        <el-form-item label="主推旗舰卡">
          <el-switch v-model="form.is_featured" />
          <div class="field-hint">开启后该卡在小程序以深绿旗舰卡置顶展示（每门店最多 1 张，开启将自动替换原主推；全关则为极简全白卡）</div>
        </el-form-item>

        <el-form-item label="上架售卖">
          <el-switch v-model="form.is_active" :active-value="1" :inactive-value="0" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
      </template>
    </el-dialog>

    <!-- 一键导入标准模板弹窗 -->
    <el-dialog v-model="tplVisible" :title="`导入标准套餐模板 · ${storeLabel}`" :width="isMobile ? '94%' : '680px'">
      <el-alert
        type="info"
        :closable="false"
        class="page-tip"
        title="勾选需要的套餐模板一键导入当前门店（默认跳过同名套餐，导入后可随时修改价格或上下架）。"
      />
      <el-table
        ref="tplTableRef"
        :data="templates"
        v-loading="tplLoading"
        size="small"
        @selection-change="onTplSelect"
      >
        <el-table-column type="selection" width="44" />
        <el-table-column prop="name" label="套餐名称" min-width="140" />
        <el-table-column prop="card_type_label" label="类型" width="90" />
        <el-table-column label="规格" width="130">
          <template #default="{ row }">
            <span>{{ quotaSummary(row) }}</span>
            <span v-if="row.card_type === 'hourly'" class="sub-inline">
              · {{ row.allow_multi_use ? '可分次' : '一次性' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="效期" width="76">
          <template #default="{ row }">{{ row.valid_days }}天</template>
        </el-table-column>
        <el-table-column label="参考价" width="88">
          <template #default="{ row }">¥{{ formatMoney(row.price) }}</template>
        </el-table-column>
      </el-table>
      <div class="tpl-opts">
        <el-checkbox v-model="tplImportActive">导入后立即上架（取消勾选则先以“下架”状态导入，改完价格再上架）</el-checkbox>
        <el-checkbox v-model="tplOverwrite">覆盖已存在的同名套餐</el-checkbox>
      </div>
      <template #footer>
        <el-button @click="tplVisible = false">取消</el-button>
        <el-button type="primary" :loading="tplImporting" @click="submitImportTemplates">
          确认导入（已选 {{ selectedTplKeys.length }} 项）
        </el-button>
      </template>
    </el-dialog>

    <!-- 复制到其他门店弹窗 -->
    <el-dialog v-model="copyVisible" :title="`从「${storeLabel}」复制套餐`" width="420px">
      <el-form label-width="100px">
        <el-form-item label="源门店">
          <el-input :model-value="storeLabel" disabled />
        </el-form-item>
        <el-form-item label="目标门店">
          <el-select v-model="copyTargetId" style="width: 100%">
            <el-option
              v-for="s in stores.filter(x => x.id !== storeId)"
              :key="s.id"
              :label="s.name"
              :value="s.id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="覆盖同名">
          <el-switch v-model="copyOverwrite" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="copyVisible = false">取消</el-button>
        <el-button type="primary" :loading="copying" @click="submitCopy">确认复制</el-button>
      </template>
    </el-dialog>
  </el-card>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import http from '../api/http'
import { useIsMobile } from '../composables/useIsMobile'
import { useRequiredStoreId } from '../composables/useWorkingStore'
import { isHqAdmin } from '../utils/adminAuth'
import { resolveRequiredStoreId } from '../utils/workingStore'

const isMobile = useIsMobile()
const isHq = computed(() => isHqAdmin())

const cardTypes = [
  { value: 'hourly', label: '小时卡' },
  { value: 'session', label: '次卡' },
  { value: 'daily', label: '天卡' },
  { value: 'weekly', label: '周卡' },
  { value: 'monthly', label: '月卡' },
  { value: 'night_monthly', label: '夜读月卡' },
  { value: 'quarterly', label: '季卡' },
]

interface PresetItem {
  label: string
  name: string
  quota_value: number
  valid_days: number
  allow_multi_use?: boolean
  badge?: string
  remark?: string
}

const PRESETS: Record<string, PresetItem[]> = {
  hourly: [
    { label: '4小时体验卡(一次性)', name: '4小时畅学卡', quota_value: 4, valid_days: 90, allow_multi_use: false, badge: '体验推荐', remark: '全区域通用，可约 ≤4 小时，一次性核销' },
    { label: '10小时分次卡', name: '10小时分次卡', quota_value: 10, valid_days: 90, allow_multi_use: true, badge: '可分次', remark: '90 天内可多次预约，按实际学习时长扣减' },
    { label: '50小时分次卡', name: '50小时分次卡', quota_value: 50, valid_days: 180, allow_multi_use: true, badge: '可分次', remark: '180 天内可多次预约，按实际学习时长扣减' },
  ],
  session: [
    { label: '10次卡', name: '10次畅学卡', quota_value: 10, valid_days: 90, badge: '灵活打卡', remark: '按自然日扣次，有效期内可多次预约' },
    { label: '30次卡', name: '30次畅学卡', quota_value: 30, valid_days: 360, badge: '全年通用', remark: '360 天效期，按自然日扣次' },
  ],
  daily: [
    { label: '单日卡', name: '全日畅学日卡', quota_value: 1, valid_days: 90, remark: '全天不限时，效期内预约一次即核销' },
    { label: '连续三天卡', name: '连续三天卡', quota_value: 3, valid_days: 15, badge: '短期冲刺', remark: '15 天效期内须一次预约连续 3 天' },
  ],
  weekly: [
    { label: '7天周卡', name: '通坐周卡', quota_value: 7, valid_days: 90, remark: '90 天效期内须一次预约连续 7 天' },
  ],
  monthly: [
    { label: '30天月卡', name: '通坐月卡', quota_value: 30, valid_days: 180, badge: '备考热选', remark: '180 天效期内须一次预约连续 30 天' },
    { label: '60天双月卡', name: '通坐双月卡', quota_value: 60, valid_days: 180, remark: '180 天效期内须一次预约连续 60 天' },
  ],
  night_monthly: [
    { label: '30天夜读月卡', name: '上班族夜读月卡', quota_value: 30, valid_days: 90, badge: '下班充电', remark: '周一至周五 18:00-23:30，周末及法定节假日全天可用' },
  ],
  quarterly: [
    { label: '90天季卡', name: '通坐季卡', quota_value: 90, valid_days: 180, badge: '长线备考', remark: '180 天效期内须一次预约连续 90 天' },
  ],
}

const stores = ref<any[]>([])
const storeId = ref<number | null>(null)
const typeFilter = ref<string>('')
const list = ref<any[]>([])
const loading = ref(false)
const saving = ref(false)
const togglingId = ref<number | null>(null)
const featuringId = ref<number | null>(null)
const showDialog = ref(false)
const editingId = ref<number | null>(null)

const tplVisible = ref(false)
const tplLoading = ref(false)
const tplImporting = ref(false)
const templates = ref<any[]>([])
const selectedTplKeys = ref<string[]>([])
const tplImportActive = ref(false)
const tplOverwrite = ref(false)
const tplTableRef = ref<any>(null)

const copyVisible = ref(false)
const copyTargetId = ref<number | null>(null)
const copyOverwrite = ref(false)
const copying = ref(false)

const form = reactive<any>({})

const storeLabel = computed(() => stores.value.find((s) => s.id === storeId.value)?.name || `门店 #${storeId.value}`)
const dialogTitle = computed(() => `${editingId.value ? '编辑套餐' : '新增套餐'} · ${storeLabel.value}`)
const filteredList = computed(() =>
  typeFilter.value ? list.value.filter((item) => item.card_type === typeFilter.value) : list.value,
)
const presetsForType = computed(() => PRESETS[form.card_type] || [])

const quotaFieldLabel = computed(() => {
  if (form.card_type === 'hourly') return '包含小时数'
  if (form.card_type === 'session') return '包含次数'
  return '连续天数'
})

const quotaFieldHint = computed(() => {
  if (form.card_type === 'hourly') return '例如：4 小时体验卡填 4，50 小时分次卡填 50'
  if (form.card_type === 'session') return '例如：10 次卡填 10，30 次卡填 30（按自然日扣次）'
  if (form.card_type === 'daily') return '单日卡填 1，连续三天卡填 3'
  return '购买后需一次约满的连续自然日数（如周卡 7、月卡 30、季卡 90）'
})

const suggestedValidDays = computed(() => {
  const q = Number(form.quota_value) || 1
  if (form.card_type === 'hourly') return q >= 50 ? 180 : 90
  if (form.card_type === 'session') return q >= 30 ? 360 : 90
  if (form.card_type === 'daily') return q > 1 ? 15 : 90
  if (form.card_type === 'weekly') return 90
  if (form.card_type === 'monthly') return 180
  if (form.card_type === 'quarterly') return 180
  if (form.card_type === 'night_monthly') return 90
  return 90
})

function formatMoney(v: any) {
  const n = Number(v || 0)
  return Number.isInteger(n) ? String(n) : n.toFixed(2)
}

function typeTagStyle(cardType: string) {
  if (cardType === 'hourly') return 'success'
  if (cardType === 'session') return 'warning'
  if (cardType === 'night_monthly') return 'danger'
  return ''
}

function quotaSummary(row: any) {
  const q = row.quota_value || 1
  if (row.card_type === 'hourly') return `${q} 小时`
  if (row.card_type === 'session') return `共 ${q} 次`
  if (row.card_type === 'daily') return q > 1 ? `连续 ${q} 天` : '单日全天'
  return `连续 ${q} 天`
}

function resetForm() {
  Object.assign(form, {
    card_type: 'hourly',
    name: '',
    quota_value: 4,
    valid_days: null,
    allow_multi_use: false,
    price: 0,
    original_price: null,
    night_start: '',
    night_end: '',
    badge: '',
    remark: '',
    is_featured: false,
    sort_order: 10,
    is_active: 1,
  })
}

function onCardTypeChange(val: string) {
  if (editingId.value) return
  const defaults: Record<string, { quota: number; multi: boolean }> = {
    hourly: { quota: 4, multi: false },
    session: { quota: 10, multi: false },
    daily: { quota: 1, multi: false },
    weekly: { quota: 7, multi: false },
    monthly: { quota: 30, multi: false },
    night_monthly: { quota: 30, multi: false },
    quarterly: { quota: 90, multi: false },
  }
  const d = defaults[val] || { quota: 1, multi: false }
  form.quota_value = d.quota
  form.allow_multi_use = d.multi
}

function onQuotaChange(val: number | undefined) {
  if (!editingId.value && form.card_type === 'hourly' && val != null) {
    form.allow_multi_use = val >= 50
  }
}

function applyPreset(preset: PresetItem) {
  form.name = preset.name
  form.quota_value = preset.quota_value
  form.valid_days = preset.valid_days
  if (form.card_type === 'hourly') {
    form.allow_multi_use = !!preset.allow_multi_use
  }
  form.badge = preset.badge || ''
  form.remark = preset.remark || ''
}

async function loadStores() {
  const res = await http.get('/admin/stores')
  stores.value = res.data || []
  storeId.value = resolveRequiredStoreId(stores.value[0]?.id)
}

let reqSeq = 0
async function load() {
  const id = storeId.value
  if (!id) return
  const seq = ++reqSeq
  loading.value = true
  try {
    const res = await http.get(`/admin/stores/${id}/card-packages`)
    if (seq !== reqSeq || id !== storeId.value) return
    list.value = res.data || []
  } finally {
    if (seq === reqSeq) loading.value = false
  }
}

useRequiredStoreId(storeId, () => stores.value[0]?.id, load)

function openAdd() {
  editingId.value = null
  resetForm()
  showDialog.value = true
}

function openEdit(row: any) {
  editingId.value = row.id
  Object.assign(form, {
    card_type: row.card_type,
    name: row.name,
    quota_value: row.quota_value,
    valid_days: row.valid_days,
    allow_multi_use: !!row.allow_multi_use,
    price: row.price,
    original_price: row.original_price,
    night_start: row.night_start || '',
    night_end: row.night_end || '',
    badge: row.badge || '',
    remark: row.remark || '',
    is_featured: !!row.is_featured,
    sort_order: row.sort_order,
    is_active: row.is_active,
  })
  showDialog.value = true
}

async function submit() {
  if (!storeId.value) return
  if (!String(form.name || '').trim()) {
    ElMessage.warning('请填写套餐名称')
    return
  }
  saving.value = true
  try {
    const payload = {
      name: String(form.name).trim(),
      card_type: form.card_type,
      price: form.price,
      original_price: form.original_price || null,
      quota_value: form.quota_value,
      valid_days: form.valid_days || null,
      allow_multi_use: form.card_type === 'hourly' ? !!form.allow_multi_use : false,
      night_start: form.card_type === 'night_monthly' ? (form.night_start || null) : null,
      night_end: form.card_type === 'night_monthly' ? (form.night_end || null) : null,
      badge: form.badge || null,
      remark: form.remark || null,
      is_featured: !!form.is_featured,
      sort_order: form.sort_order ?? 0,
      is_active: form.is_active ? 1 : 0,
    }
    if (editingId.value) {
      await http.patch(`/admin/card-packages/${editingId.value}`, payload)
    } else {
      await http.post(`/admin/stores/${storeId.value}/card-packages`, payload)
    }
    ElMessage.success('已保存')
    showDialog.value = false
    load()
  } finally {
    saving.value = false
  }
}

async function toggleActive(row: any, active: boolean) {
  togglingId.value = row.id
  try {
    await http.patch(`/admin/card-packages/${row.id}`, { is_active: active ? 1 : 0 })
    row.is_active = active ? 1 : 0
    ElMessage.success(active ? '已上架到小程序' : '已下架')
  } finally {
    togglingId.value = null
  }
}

async function toggleFeatured(row: any, featured: boolean) {
  featuringId.value = row.id
  try {
    await http.patch(`/admin/card-packages/${row.id}`, { is_featured: featured })
    ElMessage.success(featured ? `已将「${row.name}」设为主推旗舰卡` : '已取消主推')
    await load()
  } finally {
    featuringId.value = null
  }
}

async function removePackage(row: any) {
  await ElMessageBox.confirm(
    `确定删除「${storeLabel.value}」的套餐「${row.name}」吗？历史购买订单记录仍会保留。`,
    '删除确认',
    { type: 'warning' },
  )
  const res: any = await http.delete(`/admin/card-packages/${row.id}`)
  if (res.data?.deleted === false) ElMessage.warning(res.message)
  else ElMessage.success('已删除')
  load()
}

async function openTemplates() {
  tplVisible.value = true
  tplImportActive.value = false
  tplOverwrite.value = false
  tplLoading.value = true
  try {
    const res = await http.get('/admin/card-packages/templates')
    templates.value = res.data || []
    await nextTick()
    if (tplTableRef.value) {
      const existingNames = new Set(list.value.map((x) => x.name))
      templates.value.forEach((row) => {
        if (!existingNames.has(row.name)) {
          tplTableRef.value.toggleRowSelection(row, true)
        }
      })
    }
  } finally {
    tplLoading.value = false
  }
}

function onTplSelect(rows: any[]) {
  selectedTplKeys.value = rows.map((r) => r.key)
}

async function submitImportTemplates() {
  if (!storeId.value) return
  if (!selectedTplKeys.value.length) {
    ElMessage.warning('请至少勾选一个模板')
    return
  }
  tplImporting.value = true
  try {
    const res = await http.post(`/admin/stores/${storeId.value}/card-packages/import-templates`, {
      keys: selectedTplKeys.value,
      is_active: tplImportActive.value ? 1 : 0,
      overwrite: tplOverwrite.value,
    })
    const { added, updated, skipped } = res.data || {}
    ElMessage.success(`导入完成：新增 ${added || 0}，更新 ${updated || 0}，跳过 ${skipped || 0}`)
    tplVisible.value = false
    load()
  } finally {
    tplImporting.value = false
  }
}

function openCopy() {
  if (!storeId.value) return
  copyTargetId.value = stores.value.find((s) => s.id !== storeId.value)?.id || null
  copyOverwrite.value = false
  copyVisible.value = true
}

async function submitCopy() {
  if (!storeId.value || !copyTargetId.value) {
    ElMessage.warning('请选择目标门店')
    return
  }
  copying.value = true
  try {
    const res = await http.post(
      `/admin/stores/${storeId.value}/card-packages/copy-to/${copyTargetId.value}`,
      { overwrite: copyOverwrite.value },
    )
    ElMessage.success(`复制完成：新增 ${res.data.added}，更新 ${res.data.updated}`)
    copyVisible.value = false
  } finally {
    copying.value = false
  }
}

onMounted(async () => {
  await loadStores()
  await load()
})
</script>

<style scoped>
.header-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.left,
.right-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.page-tip {
  margin-bottom: 14px;
}
.pkg-name-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.pkg-name-text {
  font-weight: 600;
}
.sub-line {
  margin-top: 3px;
  font-size: 12px;
  color: #909399;
}
.sub-inline {
  font-size: 12px;
  color: #909399;
}
.price-text {
  font-weight: 600;
  color: #303133;
}
.orig-price {
  font-size: 12px;
  color: #909399;
  text-decoration: line-through;
}
.field-hint {
  margin-top: 6px;
  font-size: 12px;
  color: #909399;
  line-height: 1.4;
}
.preset-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.tpl-opts {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.empty-tip {
  padding: 24px 0 8px;
  text-align: center;
  font-size: 13px;
  color: #909399;
}
</style>
