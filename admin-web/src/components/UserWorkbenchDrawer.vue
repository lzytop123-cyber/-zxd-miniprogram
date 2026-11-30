<template>
  <el-drawer
    v-model="userDrawerState.visible"
    :title="profile ? `学员工作台 · ${profile.nickname || '未命名'} (#${profile.id})` : '学员工作台'"
    :size="isMobile ? '96%' : '620px'"
    append-to-body
  >
    <div v-loading="loading" class="uw-body">
      <template v-if="profile">
        <div class="uw-hero">
          <div class="uw-avatar">{{ (profile.nickname || '学').slice(0, 1) }}</div>
          <div class="uw-meta">
            <div class="uw-name-row">
              <strong>{{ profile.nickname || '未命名用户' }}</strong>
              <el-tag size="small" type="info">#{{ profile.id }}</el-tag>
              <el-tag v-if="profile.study_goal_label" size="small" type="warning">{{ profile.study_goal_label }}</el-tag>
            </div>
            <div class="uw-phone-row">
              <span>{{ profile.phone || '未绑定手机号' }}</span>
              <el-button
                v-if="profile.phone"
                link
                type="primary"
                size="small"
                @click="copyText(profile.phone, '手机号')"
              >复制</el-button>
            </div>
          </div>
        </div>

        <div class="uw-stats">
          <div class="uw-stat">
            <span class="k">钱包余额</span>
            <b>¥{{ profile.balance ?? 0 }}</b>
          </div>
          <div class="uw-stat">
            <span class="k">有效期限卡</span>
            <b>{{ activeCardCount }}</b>
          </div>
          <div class="uw-stat">
            <span class="k">已付订单</span>
            <b>{{ profile.paid_order_count ?? (overview.orders || []).length }}</b>
          </div>
          <div class="uw-stat">
            <span class="k">积分</span>
            <b>{{ profile.total_points ?? 0 }}</b>
          </div>
        </div>

        <div class="uw-actions">
          <el-button type="success" size="small" @click="goIssueCard">给 TA 发卡</el-button>
          <el-button type="primary" size="small" @click="goCreateReservation">代 TA 预约</el-button>
          <el-button size="small" @click="userDrawerState.tab = 'balance'">调余额 / 积分</el-button>
          <el-button size="small" plain @click="reload">刷新</el-button>
        </div>

        <el-tabs v-model="userDrawerState.tab" class="uw-tabs">
          <el-tab-pane :label="`期限卡 (${(overview.cards || []).length})`" name="cards">
            <el-table :data="overview.cards || []" size="small" stripe max-height="380">
              <el-table-column prop="card_name" label="名称" min-width="130" show-overflow-tooltip />
              <el-table-column label="效期" min-width="160">
                <template #default="{ row }">
                  <div>{{ row.validity_range || (row.start_date && row.end_date ? `${row.start_date} ~ ${row.end_date}` : '-') }}</div>
                  <div v-if="row.validity_days_remaining != null && row.status === 1 && row.validity_days_remaining <= 3 && row.validity_days_remaining >= 0" class="uw-urgent">
                    {{ row.validity_days_remaining === 0 ? '今日到期' : `仅剩 ${row.validity_days_remaining} 天` }}
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="余量" width="84">
                <template #default="{ row }">
                  <span v-if="row.remaining_hours != null">{{ row.remaining_hours }}h</span>
                  <span v-else-if="row.remaining_sessions != null">{{ row.remaining_sessions }}次</span>
                  <span v-else>-</span>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="66">
                <template #default="{ row }">
                  <el-tag :type="row.status === 1 ? 'success' : 'info'" size="small">
                    {{ row.status === 1 ? '有效' : '失效' }}
                  </el-tag>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane :label="`预约订单 (${(overview.orders || []).length})`" name="orders">
            <el-table :data="overview.orders || []" size="small" stripe max-height="380">
              <el-table-column label="订单号" min-width="145">
                <template #default="{ row }">
                  <span class="mono copyable" title="点击复制订单号" @click="copyText(row.order_no, '订单号')">{{ row.order_no }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="seat_code" label="座位" width="64" />
              <el-table-column prop="status_label" label="状态" width="76" />
              <el-table-column label="开始时间" min-width="130">
                <template #default="{ row }">{{ String(row.start_time || '').replace('T', ' ').slice(0, 16) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="76" fixed="right">
                <template #default="{ row }">
                  <el-button link type="primary" size="small" @click="goHandleOrder(row.order_no)">处理</el-button>
                </template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane :label="`兑换记录 (${(overview.exchanges || []).length})`" name="exchanges">
            <el-table :data="overview.exchanges || []" size="small" stripe max-height="380">
              <el-table-column prop="deal_name" label="商品" min-width="130" show-overflow-tooltip />
              <el-table-column label="券码" min-width="135">
                <template #default="{ row }">
                  <span class="mono copyable" title="点击复制券码" @click="copyText(row.coupon_code, '券码')">{{ row.coupon_code || '-' }}</span>
                </template>
              </el-table-column>
              <el-table-column label="状态" width="74">
                <template #default="{ row }">
                  <el-tag :type="row.status === 'verified' ? 'success' : row.status === 'refunded' ? 'danger' : 'warning'" size="small">
                    {{ ({ verified: '已核销', pending: '待处理', refunded: '已退款' } as Record<string, string>)[row.status] || row.status }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="时间" min-width="125">
                <template #default="{ row }">{{ String(row.created_at || '').replace('T', ' ').slice(0, 16) }}</template>
              </el-table-column>
            </el-table>
          </el-tab-pane>

          <el-tab-pane label="调余额 / 积分" name="balance">
            <div class="uw-section">
              <div class="uw-section-title">调整余额（正数充值，负数扣减）</div>
              <div class="uw-inline">
                <el-input-number v-model="adjustAmount" :precision="2" :step="10" style="width:140px" />
                <el-input v-model="adjustRemark" placeholder="备注（可选）" style="flex:1" />
                <el-button type="primary" :loading="submitting" @click="submitBalance">确认</el-button>
              </div>
              <div class="uw-pills">
                <button v-for="n in [50, 100, 200, -50]" :key="n" type="button" @click="adjustAmount = n">
                  {{ n > 0 ? `+¥${n}` : `-¥${Math.abs(n)}` }}
                </button>
              </div>
            </div>

            <div class="uw-section">
              <div class="uw-section-title">调整积分（正数增加，负数扣减）</div>
              <div class="uw-inline">
                <el-input-number v-model="adjustPoints" :step="10" style="width:140px" />
                <el-input v-model="adjustPointsRemark" placeholder="备注（可选）" style="flex:1" />
                <el-button type="primary" :loading="submitting" @click="submitPoints">确认</el-button>
              </div>
            </div>
          </el-tab-pane>
        </el-tabs>
      </template>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import http from '../api/http'
import { useIsMobile } from '../composables/useIsMobile'
import { copyText } from '../utils/clipboard'
import { closeUserDrawer, userDrawerState } from '../utils/userDrawer'

const router = useRouter()
const isMobile = useIsMobile()

const loading = ref(false)
const submitting = ref(false)
const profile = ref<any>(null)
const overview = ref<any>({ orders: [], cards: [], exchanges: [], wallet_logs: [] })
const adjustAmount = ref(0)
const adjustRemark = ref('')
const adjustPoints = ref(0)
const adjustPointsRemark = ref('')

const activeCardCount = computed(() =>
  (overview.value.cards || []).filter((c: any) => c.status === 1).length,
)

async function reload() {
  const uid = userDrawerState.userId
  if (!uid) return
  loading.value = true
  try {
    const res = await http.get(`/admin/users/${uid}/overview`)
    overview.value = res.data || { orders: [], cards: [], exchanges: [], wallet_logs: [] }
    profile.value = res.data?.profile || { id: uid }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.detail || e?.message || '加载学员信息失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => [userDrawerState.visible, userDrawerState.userId, userDrawerState.tick],
  ([vis]) => {
    if (vis && userDrawerState.userId) {
      adjustAmount.value = 0
      adjustRemark.value = ''
      adjustPoints.value = 0
      adjustPointsRemark.value = ''
      void reload()
    }
  },
)

function goIssueCard() {
  if (!profile.value?.id) return
  const id = String(profile.value.id)
  closeUserDrawer()
  router.push({ path: '/period-cards', query: { userId: id, issue: '1' } })
}

function goCreateReservation() {
  if (!profile.value?.id) return
  const id = String(profile.value.id)
  closeUserDrawer()
  router.push({ path: '/reservations', query: { create: '1', user_id: id } })
}

function goHandleOrder(orderNo: string) {
  if (!orderNo) return
  closeUserDrawer()
  router.push({ path: '/reservations', query: { keyword: orderNo } })
}

async function submitBalance() {
  if (!profile.value?.id || !adjustAmount.value) {
    ElMessage.warning('请输入非零调整金额')
    return
  }
  submitting.value = true
  try {
    await http.post(`/admin/users/${profile.value.id}/adjust-balance`, {
      amount: adjustAmount.value,
      remark: adjustRemark.value,
    })
    ElMessage.success('余额已调整')
    adjustAmount.value = 0
    adjustRemark.value = ''
    await reload()
  } finally {
    submitting.value = false
  }
}

async function submitPoints() {
  if (!profile.value?.id || !adjustPoints.value) {
    ElMessage.warning('请输入非零调整积分')
    return
  }
  submitting.value = true
  try {
    await http.post(`/admin/users/${profile.value.id}/adjust-points`, {
      delta: adjustPoints.value,
      remark: adjustPointsRemark.value,
    })
    ElMessage.success('积分已调整')
    adjustPoints.value = 0
    adjustPointsRemark.value = ''
    await reload()
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.uw-body { display: flex; flex-direction: column; gap: 14px; }
.uw-hero { display: flex; align-items: center; gap: 12px; }
.uw-avatar {
  width: 44px; height: 44px; border-radius: 12px;
  background: #14161a; color: #ffd000;
  display: grid; place-items: center; font-size: 18px; font-weight: 700; flex-shrink: 0;
}
.uw-meta { flex: 1; min-width: 0; }
.uw-name-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 16px; color: #16171d; }
.uw-phone-row { display: flex; align-items: center; gap: 6px; font-size: 13px; color: #606266; margin-top: 2px; }
.uw-stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
.uw-stat {
  background: #f5f7fa; border-radius: 8px; padding: 10px 12px;
  display: flex; flex-direction: column; gap: 2px;
}
.uw-stat .k { font-size: 11px; color: #909399; }
.uw-stat b { font-size: 16px; color: #16171d; font-variant-numeric: tabular-nums; }
.uw-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.uw-tabs { margin-top: 2px; }
.uw-urgent { font-size: 11px; color: #f56c6c; font-weight: 600; }
.mono { font-family: 'Consolas', 'Menlo', monospace; font-size: 12px; }
.copyable { cursor: pointer; color: #409eff; }
.copyable:hover { text-decoration: underline; }
.uw-section { margin-bottom: 18px; }
.uw-section-title { font-size: 13px; font-weight: 600; color: #303133; margin-bottom: 8px; }
.uw-inline { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.uw-pills { display: flex; gap: 6px; margin-top: 8px; flex-wrap: wrap; }
.uw-pills button {
  border: 1px solid #dcdfe6; background: #fff; color: #606266;
  border-radius: 999px; padding: 3px 10px; font-size: 12px; cursor: pointer;
}
.uw-pills button:hover { border-color: #409eff; color: #409eff; }
@media (max-width: 600px) {
  .uw-stats { grid-template-columns: repeat(2, 1fr); }
}
</style>
