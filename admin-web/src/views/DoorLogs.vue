<template>
  <el-card>
    <template #header>
      <div class="header-row">
        <span>开门记录</span>
        <el-button @click="load">刷新</el-button>
      </div>
    </template>

    <el-form inline class="filters" @submit.prevent>
      <el-form-item label="用户">
        <el-input
          v-model="filters.keyword"
          placeholder="手机号 / 昵称"
          clearable
          style="width:170px"
          @keyup.enter="search"
        />
      </el-form-item>
      <el-form-item label="门锁">
        <el-select v-model="filters.lock_id" clearable placeholder="全部" style="width:140px">
          <el-option v-for="l in locks" :key="l.id" :label="l.lock_name || `锁#${l.id}`" :value="l.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="结果">
        <el-select v-model="filters.result" clearable placeholder="全部" style="width:110px">
          <el-option label="成功" :value="1" />
          <el-option label="失败" :value="0" />
        </el-select>
      </el-form-item>
      <el-form-item label="日期">
        <el-date-picker
          v-model="dateRange"
          type="daterange"
          value-format="YYYY-MM-DD"
          start-placeholder="开始"
          end-placeholder="结束"
          style="width:240px"
        />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" @click="search">查询</el-button>
        <el-button @click="reset">重置</el-button>
      </el-form-item>
    </el-form>

    <!-- 手机端卡片列表 -->
    <div v-if="isMobile" v-loading="loading" class="m-card-list">
      <div v-for="row in list" :key="row.id" class="m-card">
        <div class="m-card-head">
          <div>
            <div class="m-card-title">{{ row.lock_name || '门锁' }} · {{ row.open_type_label || row.open_type || '-' }}</div>
            <div class="m-card-sub">{{ row.opened_at }}</div>
          </div>
          <el-tag :type="row.result === 1 ? 'success' : 'danger'" size="small">
            {{ row.result === 1 ? '成功' : '失败' }}
          </el-tag>
        </div>
        <div class="m-card-grid">
          <div class="m-card-field">
            <span class="k">用户</span>
            <span class="v">{{ row.user_nickname || '-' }} <span v-if="row.user_phone" class="sub">{{ row.user_phone }}</span></span>
          </div>
          <div class="m-card-field">
            <span class="k">订单号</span>
            <span class="v mono">{{ row.order_no || '-' }}</span>
          </div>
          <div v-if="row.fail_reason" class="m-card-field full">
            <span class="k">备注 / 原因</span>
            <span class="v">{{ row.fail_reason }}</span>
          </div>
        </div>
      </div>
      <div v-if="!loading && !list.length" class="m-empty">暂无开门记录</div>
    </div>

    <el-table v-else :data="list" v-loading="loading" stripe :row-class-name="({ row }: any) => row.result === 0 ? 'row-fail' : ''">
      <el-table-column prop="opened_at" label="时间" width="170" />
      <el-table-column label="门锁" width="100">
        <template #default="{ row }">{{ row.lock_name || '-' }}</template>
      </el-table-column>
      <el-table-column label="用户" width="150">
        <template #default="{ row }">
          <div>
            <button v-if="row.user_id" type="button" class="user-link" @click="openUserDrawer(row.user_id, 'orders')">
              {{ row.user_nickname || `用户#${row.user_id}` }}
            </button>
            <span v-else>{{ row.user_nickname || '-' }}</span>
          </div>
          <div class="sub">
            <span v-if="row.user_phone" class="copy-inline" title="点击复制手机号" @click="copyText(row.user_phone, '手机号')">{{ row.user_phone }}</span>
            <span v-else>{{ row.user_id ? `ID ${row.user_id}` : '-' }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="订单号" min-width="165" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.order_no" class="mono copy-inline" title="点击复制订单号" @click="copyText(row.order_no, '订单号')">{{ row.order_no }}</span>
          <span v-else>-</span>
        </template>
      </el-table-column>
      <el-table-column label="方式" width="90">
        <template #default="{ row }">{{ row.open_type_label || row.open_type || '-' }}</template>
      </el-table-column>
      <el-table-column label="结果" width="90">
        <template #default="{ row }">
          <el-tag :type="row.result === 1 ? 'success' : 'danger'" size="small">
            {{ row.result === 1 ? '成功' : '失败' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="fail_reason" label="失败原因" min-width="160" show-overflow-tooltip />
    </el-table>

    <div class="pager">
      <el-pagination
        v-model:current-page="page"
        :page-size="pageSize"
        :total="total"
        :layout="isMobile ? 'prev, pager, next' : 'total, prev, pager, next'"
        @current-change="load"
      />
    </div>
  </el-card>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import http from '../api/http'
import { useIsMobile } from '../composables/useIsMobile'
import { copyText } from '../utils/clipboard'
import { openUserDrawer } from '../utils/userDrawer'
import { onWorkingStoreChange, resolveFilterStoreId, workingStoreParams } from '../utils/workingStore'

const isMobile = useIsMobile()
const list = ref<any[]>([])
const locks = ref<any[]>([])
const loading = ref(false)
const page = ref(1)
const pageSize = 20
const total = ref(0)
const dateRange = ref<[string, string] | null>(null)

const filters = reactive<{
  keyword: string
  lock_id: number | null
  result: number | null
}>({
  keyword: '',
  lock_id: null,
  result: null,
})

async function loadLocks() {
  const res = await http.get('/admin/locks', { params: workingStoreParams() })
  locks.value = res.data || []
}

async function load() {
  loading.value = true
  try {
    const params: Record<string, unknown> = {
      page: page.value,
      page_size: pageSize,
      ...workingStoreParams(),
    }
    if (filters.keyword.trim()) params.keyword = filters.keyword.trim()
    if (filters.lock_id != null) params.lock_id = filters.lock_id
    if (filters.result != null) params.result = filters.result
    if (dateRange.value?.[0]) params.date_from = dateRange.value[0]
    if (dateRange.value?.[1]) params.date_to = dateRange.value[1]
    const res = await http.get('/admin/door-logs', { params })
    list.value = res.data.items || []
    total.value = res.data.total || 0
  } finally {
    loading.value = false
  }
}

function search() {
  page.value = 1
  load()
}

function reset() {
  filters.keyword = ''
  filters.lock_id = null
  filters.result = null
  dateRange.value = null
  page.value = 1
  load()
}

let offWorkingStore: (() => void) | undefined

onMounted(async () => {
  await loadLocks()
  await load()
  offWorkingStore = onWorkingStoreChange(async () => {
    filters.lock_id = null
    page.value = 1
    await loadLocks()
    await load()
  })
})

onUnmounted(() => offWorkingStore?.())
</script>

<style scoped>
.header-row { display: flex; justify-content: space-between; align-items: center; }
.filters { margin-bottom: 8px; }
.sub { font-size: 12px; color: #999; }
.mono { font-family: 'Consolas', 'Menlo', monospace; }
.user-link {
  border: 0; background: transparent; padding: 0; color: #409eff; font-weight: 500;
  cursor: pointer; font-size: inherit; text-align: left;
}
.user-link:hover { text-decoration: underline; }
.copy-inline { cursor: pointer; }
.copy-inline:hover { color: #409eff; text-decoration: underline; }
:deep(.row-fail td) { background: #fef2f2 !important; }
.pager { margin-top: 16px; display: flex; justify-content: flex-end; }
.m-card-list { display: flex; flex-direction: column; gap: 10px; }
.m-card { border: 1px solid #ebeef5; border-radius: 10px; padding: 12px; background: #fff; }
.m-card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 8px; }
.m-card-title { font-size: 14px; font-weight: 600; color: #303133; }
.m-card-sub { font-size: 12px; color: #909399; margin-top: 2px; }
.m-card-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 10px; font-size: 12px; }
.m-card-field { display: flex; flex-direction: column; gap: 2px; }
.m-card-field.full { grid-column: 1 / -1; }
.m-card-field .k { color: #909399; }
.m-card-field .v { color: #303133; word-break: break-all; }
.m-empty { text-align: center; padding: 32px 0; color: #909399; font-size: 13px; }
</style>
