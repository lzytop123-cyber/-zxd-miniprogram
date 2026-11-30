<template>
  <el-card style="margin-bottom:12px">
    <template #header>
      <div class="header-row">
        <span>核销来源统计</span>
        <el-select v-model="statsRange" style="width:140px" @change="loadStats">
          <el-option label="本月" value="month" />
          <el-option label="近 7 天" value="7" />
          <el-option label="近 30 天" value="30" />
          <el-option label="近 90 天" value="90" />
          <el-option label="近 365 天" value="365" />
          <el-option label="全部（历史累计）" value="all" />
        </el-select>
      </div>
    </template>
    <div v-loading="statsLoading" class="stat-grid">
      <div class="stat-tile meituan">
        <div class="stat-label">美团（含大众点评）</div>
        <div class="stat-amt">¥{{ stats.meituan?.amount ?? 0 }}</div>
        <div class="stat-sub">
          {{ stats.meituan?.count ?? 0 }} 笔
          <span v-if="stats.meituan?.refund_amount" class="refund-tag">退 ¥{{ stats.meituan.refund_amount }}</span>
        </div>
      </div>
      <div class="stat-tile douyin">
        <div class="stat-label">抖音</div>
        <div class="stat-amt">¥{{ stats.douyin?.amount ?? 0 }}</div>
        <div class="stat-sub">
          {{ stats.douyin?.count ?? 0 }} 笔
          <span v-if="stats.douyin?.refund_amount" class="refund-tag">退 ¥{{ stats.douyin.refund_amount }}</span>
        </div>
      </div>
      <div class="stat-tile wechat">
        <div class="stat-label">
          微信支付
          <el-tooltip v-if="stats.wechat_pay?.detail" placement="top">
            <template #content>
              <div>买卡 ¥{{ stats.wechat_pay.detail.card_purchase.amount }}（{{ stats.wechat_pay.detail.card_purchase.count }} 笔，退 ¥{{ stats.wechat_pay.detail.card_purchase.refund_amount }}）</div>
              <div>预约 ¥{{ stats.wechat_pay.detail.reservation.amount }}（{{ stats.wechat_pay.detail.reservation.count }} 笔，退 ¥{{ stats.wechat_pay.detail.reservation.refund_amount }}）</div>
              <div>充值 ¥{{ stats.wechat_pay.detail.recharge.amount }}（{{ stats.wechat_pay.detail.recharge.count }} 笔，退 ¥{{ stats.wechat_pay.detail.recharge.refund_amount }}）</div>
            </template>
            <el-icon style="vertical-align:middle;color:#999"><QuestionFilled /></el-icon>
          </el-tooltip>
        </div>
        <div class="stat-amt">¥{{ stats.wechat_pay?.amount ?? 0 }}</div>
        <div class="stat-sub">
          {{ stats.wechat_pay?.count ?? 0 }} 笔
          <span v-if="stats.wechat_pay?.refund_amount" class="refund-tag">退 ¥{{ stats.wechat_pay.refund_amount }}</span>
        </div>
      </div>
      <div class="stat-tile refund">
        <div class="stat-label">退款合计</div>
        <div class="stat-amt">¥{{ stats.refund?.amount ?? 0 }}</div>
        <div class="stat-sub">{{ stats.refund?.count ?? 0 }} 笔</div>
      </div>
      <div class="stat-tile total">
        <div class="stat-label">净收入（收入 − 退款）</div>
        <div class="stat-amt">¥{{ stats.total?.amount ?? 0 }}</div>
        <div class="stat-sub">毛收入 ¥{{ stats.total?.gross ?? 0 }}</div>
      </div>
    </div>
  </el-card>

  <el-card>
    <template #header>
      <div class="header-row">
        <div class="title-block">
          <span>团购兑换记录</span>
          <span class="month-sum">本月核销 ¥{{ monthAmount }}（{{ monthCount }} 笔）</span>
        </div>
        <div class="right">
          <el-input
            v-model="keyword"
            placeholder="手机号 / 昵称 / 券码 / 商品"
            clearable
            style="width:220px"
            @keyup.enter="search"
            @clear="search"
          />
          <el-select v-model="status" clearable placeholder="状态" style="width:110px" @change="search">
            <el-option label="已核销" value="verified" />
            <el-option label="待处理" value="pending" />
            <el-option label="已退款" value="refunded" />
          </el-select>
          <el-button @click="backfillPrices" :loading="backfilling">回填金额</el-button>
          <el-button type="primary" @click="search">查询</el-button>
        </div>
      </div>
    </template>

    <!-- 手机端卡片列表 -->
    <div v-if="isMobile" v-loading="loading" class="m-card-list">
      <div v-for="row in list" :key="row.id" class="m-card">
        <div class="m-card-head">
          <div>
            <div class="m-card-title">{{ row.deal_name || '-' }}</div>
            <div class="m-card-sub">{{ row.user_nickname || '-' }} · ID {{ row.user_id }}<span v-if="row.user_phone"> · {{ row.user_phone }}</span></div>
          </div>
          <el-tag :type="statusTagType(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
        </div>
        <div class="m-card-grid">
          <div class="m-card-field">
            <span class="k">券码</span>
            <span class="v mono">{{ row.coupon_code || '-' }}</span>
          </div>
          <div class="m-card-field">
            <span class="k">参考价</span>
            <span class="v">{{ row.deal_price != null ? `¥${row.deal_price}` : '—' }}</span>
          </div>
          <div class="m-card-field full">
            <span class="k">核销时间</span>
            <span class="v">{{ formatDateTime(row.verified_at || row.created_at) }}</span>
          </div>
        </div>
      </div>
      <div v-if="!loading && !list.length" class="m-empty">暂无兑换记录</div>
    </div>

    <el-table v-else :data="list" v-loading="loading" stripe>
      <el-table-column prop="id" label="ID" width="64" />
      <el-table-column label="用户" min-width="150">
        <template #default="{ row }">
          <div>
            <button v-if="row.user_id" type="button" class="user-link" @click="openUserDrawer(row.user_id, 'exchanges')">
              {{ row.user_nickname || `用户#${row.user_id}` }}
            </button>
            <span v-else>{{ row.user_nickname || '-' }}</span>
          </div>
          <div class="sub">
            ID {{ row.user_id || '-' }}
            <span v-if="row.user_phone" class="copy-inline" title="点击复制手机号" @click="copyText(row.user_phone, '手机号')"> · {{ row.user_phone }}</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="deal_name" label="商品" min-width="170" show-overflow-tooltip />
      <el-table-column label="券码" width="160" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.coupon_code" class="mono copy-inline" title="点击复制券码" @click="copyText(row.coupon_code, '券码')">{{ row.coupon_code }}</span>
          <span v-else>-</span>
        </template>
      </el-table-column>
      <el-table-column prop="deal_type" label="类型" width="95" />
      <el-table-column label="参考价" width="95">
        <template #default="{ row }">
          <span v-if="row.deal_price != null">¥{{ row.deal_price }}</span>
          <span v-else class="sub">—</span>
        </template>
      </el-table-column>
      <el-table-column prop="status" label="状态" width="88">
        <template #default="{ row }">
          <el-tag :type="statusTagType(row.status)" size="small">{{ statusLabel(row.status) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="核销时间" width="160">
        <template #default="{ row }">{{ formatDateTime(row.verified_at) }}</template>
      </el-table-column>
      <el-table-column label="创建时间" width="160">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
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
  </el-card>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import { QuestionFilled } from '@element-plus/icons-vue'
import http from '../api/http'
import { useIsMobile } from '../composables/useIsMobile'
import { copyText } from '../utils/clipboard'
import { openUserDrawer } from '../utils/userDrawer'
import { onWorkingStoreChange, workingStoreParams } from '../utils/workingStore'

const route = useRoute()
const isMobile = useIsMobile()
const list = ref<any[]>([])
const loading = ref(false)
const page = ref(1)
const total = ref(0)
const keyword = ref('')
const status = ref<string | null>(null)
const monthAmount = ref(0)
const monthCount = ref(0)
const backfilling = ref(false)
const statsRange = ref('month')
const stats = ref<any>({})
const statsLoading = ref(false)

function statusLabel(s: string) {
  return ({ verified: '已核销', pending: '待处理', refunded: '已退款' } as Record<string, string>)[s] || s
}
function statusTagType(s: string) {
  if (s === 'verified') return 'success'
  if (s === 'refunded') return 'danger'
  return 'warning'
}
function formatDateTime(v?: string | null) {
  if (!v) return '-'
  return String(v).replace('T', ' ').slice(0, 16)
}

async function loadStats() {
  statsLoading.value = true
  try {
    const res = await http.get('/admin/stats/verify-by-source', {
      params: workingStoreParams({ range: statsRange.value }),
    })
    stats.value = res.data || {}
  } finally {
    statsLoading.value = false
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
    if (status.value) params.status = status.value
    const res = await http.get('/admin/exchange-records', { params })
    list.value = res.data.items
    total.value = res.data.total
    monthAmount.value = res.data.month_verify_amount ?? 0
    monthCount.value = res.data.month_verify_count ?? 0
  } finally {
    loading.value = false
  }
}

async function backfillPrices() {
  backfilling.value = true
  try {
    const res = await http.post('/admin/exchange-records/backfill-prices')
    ElMessage.success(res.message || '回填完成')
    await load()
  } catch (e: any) {
    ElMessage.error(e?.message || '回填失败')
  } finally {
    backfilling.value = false
  }
}

function search() {
  page.value = 1
  load()
}

let offWorkingStore: (() => void) | undefined
onMounted(() => {
  if (typeof route.query.keyword === 'string' && route.query.keyword.trim()) {
    keyword.value = route.query.keyword.trim()
  }
  load()
  loadStats()
  offWorkingStore = onWorkingStoreChange(() => {
    page.value = 1
    load()
    loadStats()
  })
})
onUnmounted(() => offWorkingStore?.())
</script>

<style scoped>
.header-row { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.title-block { display: flex; align-items: baseline; gap: 12px; }
.month-sum { font-size: 13px; color: #67c23a; font-weight: 600; }
.right { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.sub { font-size: 12px; color: #999; }
.mono { font-family: 'Consolas', 'Menlo', monospace; }
.user-link {
  border: 0; background: transparent; padding: 0; color: #409eff; font-weight: 500;
  cursor: pointer; font-size: inherit; text-align: left;
}
.user-link:hover { text-decoration: underline; }
.copy-inline { cursor: pointer; }
.copy-inline:hover { color: #409eff; text-decoration: underline; }
.pager { margin-top: 16px; display: flex; justify-content: flex-end; }
.stat-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; }
@media (max-width: 768px) {
  .stat-grid { grid-template-columns: repeat(2, 1fr); }
}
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
.stat-tile { padding: 14px 16px; border-radius: 8px; background: #f5f7fa; border-left: 4px solid #dcdfe6; }
.stat-tile.meituan { border-left-color: #ffd100; }
.stat-tile.douyin { border-left-color: #000; }
.stat-tile.wechat { border-left-color: #07c160; }
.stat-tile.refund { border-left-color: #f56c6c; background: #fef0f0; }
.stat-tile.total { border-left-color: #409eff; background: #ecf5ff; }
.stat-label { font-size: 13px; color: #606266; margin-bottom: 6px; }
.stat-amt { font-size: 22px; font-weight: 700; color: #303133; }
.stat-tile.refund .stat-amt { color: #f56c6c; }
.stat-tile.total .stat-amt { color: #409eff; }
.stat-sub { font-size: 12px; color: #909399; margin-top: 2px; }
.refund-tag { color: #f56c6c; margin-left: 6px; }
</style>
