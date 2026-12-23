<template>
  <div class="shell" :class="{ collapsed, drawer: mobileOpen }">
    <!-- 移动端遮罩层（独立元素，确保点击可关闭） -->
    <div v-if="mobileOpen" class="drawer-mask" @click="mobileOpen = false" />

    <!-- 侧栏 -->
    <aside class="aside">
      <div class="brand">
        <div class="brand-mark">知</div>
        <div class="brand-text" v-show="!collapsed || isMobile">
          <b>知行岛后台</b>
          <span>v {{ version }}</span>
        </div>
        <button class="drawer-close mobile-only" type="button" aria-label="关闭菜单" @click="mobileOpen = false">
          <el-icon><Close /></el-icon>
        </button>
      </div>

      <div v-if="isMobile && (isHq || boundStoreName)" class="aside-store">
        <span class="aside-store-label">{{ isHq ? '当前门店' : '所属门店' }}</span>
        <el-select
          v-if="isHq"
          v-model="workingStore"
          size="small"
          style="width: 100%"
          @change="onWorkingStorePick"
        >
          <el-option label="全部门店" :value="0" />
          <el-option v-for="s in storeOptions" :key="s.id" :label="s.name" :value="s.id" />
        </el-select>
        <div v-else class="aside-store-locked">{{ boundStoreName }}</div>
      </div>

      <div class="aside-scroll">
        <el-menu
          :default-active="route.path"
          :collapse="collapsed && !isMobile"
          :collapse-transition="false"
          router
          class="nav"
        >
          <template v-for="item in menu" :key="item.title">
            <el-menu-item v-if="!item.children" :index="item.path" @click="mobileOpen = false">
              <el-icon><component :is="item.icon" /></el-icon>
              <template #title><span>{{ item.title }}</span></template>
            </el-menu-item>
            <el-sub-menu v-else :index="item.title">
              <template #title>
                <el-icon><component :is="item.icon" /></el-icon>
                <span>{{ item.title }}</span>
              </template>
              <el-menu-item v-for="c in item.children" :key="c.path" :index="c.path" @click="mobileOpen = false">
                <span class="sub-dot"></span>{{ c.title }}
              </el-menu-item>
            </el-sub-menu>
          </template>
        </el-menu>
      </div>

      <button class="collapse-btn desktop-only" @click="collapsed = !collapsed" :title="collapsed ? '展开' : '收起'">
        <el-icon><component :is="collapsed ? Expand : Fold" /></el-icon>
      </button>
    </aside>

    <!-- 主内容 -->
    <div class="main">
      <header class="topbar">
        <div class="tl">
          <button class="icon-btn mobile-only" aria-label="打开菜单" @click="mobileOpen = !mobileOpen"><el-icon><Menu /></el-icon></button>
          <div class="crumb">
            <span class="c-group">{{ crumb.group }}</span>
            <el-icon class="c-sep"><ArrowRight /></el-icon>
            <b class="c-page">{{ crumb.page }}</b>
          </div>
        </div>
        <div class="tr">
          <div class="store-switch" v-if="isHq">
            <span class="store-switch-label">当前门店</span>
            <el-select
              v-model="workingStore"
              size="small"
              class="store-select"
              @change="onWorkingStorePick"
            >
              <el-option label="全部门店" :value="0" />
              <el-option v-for="s in storeOptions" :key="s.id" :label="s.name" :value="s.id" />
            </el-select>
          </div>
          <div class="store-switch store-switch--locked" v-else-if="boundStoreName">
            <span class="store-switch-label">本店</span>
            <span class="store-locked-name">{{ boundStoreName }}</span>
          </div>
          <button class="search-btn" aria-label="全局搜索" @click="openSearch">
            <el-icon><Search /></el-icon>
            <span>搜学员 / 订单 / 券码 / 页面</span>
            <kbd>{{ macLike ? '⌘' : 'Ctrl' }} K</kbd>
          </button>
          <el-dropdown trigger="click" @command="onQuickAction">
            <button type="button" class="quick-act-btn">
              <el-icon><Plus /></el-icon>
              <span>快捷办理</span>
            </button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item v-if="canAccessPath('/reservations')" command="book">
                  <el-icon><Calendar /></el-icon>代同学预约
                </el-dropdown-item>
                <el-dropdown-item v-if="canAccessPath('/period-cards')" command="issue_card">
                  <el-icon><Ticket /></el-icon>手动发放期限卡
                </el-dropdown-item>
                <el-dropdown-item v-if="canAccessPath('/receipts')" command="receipt">
                  <el-icon><Wallet /></el-icon>登记收款 / 对账
                </el-dropdown-item>
                <el-dropdown-item v-if="canAccessPath('/locks')" divided command="unlock_door">
                  <el-icon><Key /></el-icon>远程开大门
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-popover placement="bottom-end" :width="isMobile ? 296 : 320" trigger="click" @show="loadNotifications(false)">
            <template #reference>
              <button class="icon-btn notify" aria-label="待办提醒"><el-icon><Bell /></el-icon><span v-if="notifyCount" class="notify-dot">{{ notifyCount }}</span></button>
            </template>
            <div class="notify-panel">
              <div class="np-head"><b>待办提醒</b><a v-if="notifications.length" @click="clearNotify">全部忽略</a></div>
              <div v-if="notifications.length" class="np-list">
                <a v-for="n in notifications" :key="n.id" class="np-item" @click="onNotify(n)">
                  <span class="np-icon" :class="n.kind"><el-icon><component :is="n.icon" /></el-icon></span>
                  <div><b>{{ n.title }}</b><i>{{ n.time }}</i></div>
                </a>
              </div>
              <div v-else class="np-empty">暂无待办提醒</div>
            </div>
          </el-popover>
          <el-dropdown trigger="click" @command="onUserAction">
            <div class="user-chip">
              <span class="avatar">A</span>
              <span class="uname">{{ roleLabel }}</span>
              <el-icon><ArrowDown /></el-icon>
            </div>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="profile"><el-icon><User /></el-icon>账号信息</el-dropdown-item>
                <el-dropdown-item command="password"><el-icon><Key /></el-icon>修改密码</el-dropdown-item>
                <el-dropdown-item command="landing"><el-icon><HomeFilled /></el-icon>产品官网</el-dropdown-item>
                <el-dropdown-item divided command="logout"><el-icon><SwitchButton /></el-icon>退出登录</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </header>
      <main class="content"><router-view /></main>
    </div>

    <!-- 移动端底部快捷导航 -->
    <nav class="mobile-tabbar mobile-only" aria-label="快捷导航">
      <button
        v-for="tab in mobileTabs"
        :key="tab.path"
        type="button"
        class="tab-item"
        :class="{ active: route.path === tab.path }"
        @click="router.push(tab.path)"
      >
        <el-icon><component :is="tab.icon" /></el-icon>
        <span>{{ tab.label }}</span>
      </button>
      <button
        type="button"
        class="tab-item"
        :class="{ active: mobileOpen }"
        @click="mobileOpen = true"
      >
        <el-icon><Grid /></el-icon>
        <span>更多</span>
      </button>
    </nav>

    <!-- 全局万能搜索面板 -->
    <el-dialog v-model="searchOpen" width="min(600px, 94vw)" :show-close="false" class="cmdk-dialog">
      <template #header>
        <div class="cmdk-input">
          <el-icon><Search /></el-icon>
          <input v-model="searchQuery" placeholder="输入手机号 / 昵称 / 订单号 / 券码 / 页面名称..." autofocus />
          <kbd>ESC</kbd>
        </div>
      </template>
      <div class="cmdk-list" v-loading="globalSearching">
        <template v-if="searchUsersRes.length">
          <div class="cmdk-group">学员（点击打开工作台）</div>
          <a v-for="u in searchUsersRes" :key="'u-' + u.id" class="cmdk-row" @click="pickGlobalUser(u)">
            <el-icon><User /></el-icon>
            <div>
              <b>{{ u.nickname || '未命名' }} <span class="cmdk-sub">#{{ u.id }}</span></b>
              <i>{{ u.phone || '未绑手机' }} · 余额 ¥{{ u.balance ?? 0 }}</i>
            </div>
            <el-icon class="row-chev"><ArrowRight /></el-icon>
          </a>
        </template>

        <template v-if="searchOrdersRes.length">
          <div class="cmdk-group">预约订单</div>
          <a v-for="o in searchOrdersRes" :key="'o-' + o.id" class="cmdk-row" @click="pickGlobalOrder(o)">
            <el-icon><Calendar /></el-icon>
            <div>
              <b>{{ o.user_nickname || '同学' }} · 座位 {{ o.seat_code || '-' }}</b>
              <i>{{ o.order_no }} · {{ o.status_label || '' }}</i>
            </div>
            <el-icon class="row-chev"><ArrowRight /></el-icon>
          </a>
        </template>

        <template v-if="searchExchangesRes.length">
          <div class="cmdk-group">团购兑换记录</div>
          <a v-for="ex in searchExchangesRes" :key="'e-' + ex.id" class="cmdk-row" @click="pickGlobalExchange(ex)">
            <el-icon><Ticket /></el-icon>
            <div>
              <b>{{ ex.deal_name || '团购券' }} · {{ ex.user_nickname || '-' }}</b>
              <i>券码 {{ ex.coupon_code }}</i>
            </div>
            <el-icon class="row-chev"><ArrowRight /></el-icon>
          </a>
        </template>

        <template v-if="filteredPages.length">
          <div class="cmdk-group">功能页面</div>
          <a v-for="r in filteredPages" :key="r.path" class="cmdk-row" @click="gotoRoute(r.path)">
            <el-icon><component :is="r.icon || Grid" /></el-icon>
            <div><b>{{ r.title }}</b><i>{{ r.group }}</i></div>
            <el-icon class="row-chev"><ArrowRight /></el-icon>
          </a>
        </template>

        <div v-if="!globalSearching && !filteredPages.length && !searchUsersRes.length && !searchOrdersRes.length && !searchExchangesRes.length" class="cmdk-empty">
          未找到匹配项
        </div>
      </div>
    </el-dialog>

    <!-- 全局 360° 学员工作台抽屉 -->
    <UserWorkbenchDrawer />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  ArrowDown, ArrowRight, Bell, Calendar, Close, Cpu, Fold, Expand, Grid, HomeFilled, Key,
  Menu, Monitor, Plus, Reading, Search, Setting, ShoppingBag, SwitchButton,
  Ticket, TrendCharts, User, Wallet, Warning,
} from '@element-plus/icons-vue'
import UserWorkbenchDrawer from '../components/UserWorkbenchDrawer.vue'
import { openUserDrawer } from '../utils/userDrawer'
import { adminSessionTick, canAccessPath, clearAdminSession, getAdminStoreName, isHqAdmin, setAdminPermissions } from '../utils/adminAuth'
import { getWorkingStoreId, onWorkingStoreChange, setWorkingStoreId, workingStoreParams } from '../utils/workingStore'
import { useIsMobile } from '../composables/useIsMobile'
import http from '../api/http'

const route = useRoute()
const router = useRouter()
const isMobile = useIsMobile()

const collapsed = ref(false)
const mobileOpen = ref(false)
watch(() => route.fullPath, () => {
  mobileOpen.value = false
})
const searchOpen = ref(false)
const searchQuery = ref('')
const version = '2.0'
const macLike = /Mac|iPhone|iPad/.test(navigator.platform)
const isHq = computed(() => isHqAdmin())
const storeOptions = ref<{ id: number; name: string }[]>([])
const workingStore = ref<number>(0)
const boundStoreName = computed(() => {
  void adminSessionTick.value
  return storeOptions.value.find((store) => store.id === getWorkingStoreId())?.name
    || getAdminStoreName()
})

function onWorkingStorePick(val: number) {
  setWorkingStoreId(val === 0 ? null : val)
}

async function loadStoreOptions() {
  try {
    const res = await http.get('/admin/stores')
    storeOptions.value = res.data || []
    const cur = getWorkingStoreId()
    workingStore.value = cur || 0
  } catch {
    storeOptions.value = []
  }
}

const roleLabel = computed(() => {
  if (isHqAdmin()) return '总部'
  const name = boundStoreName.value
  return name ? `店长 · ${name}` : '店长'
})

// ============ 菜单（日常高频平铺 + 配置与工具折叠） ============
const allMenu = [
  { title: '数据总览', path: '/dashboard', icon: TrendCharts },
  { title: '实时占座', path: '/live-board', icon: Monitor },
  { title: '预约订单', path: '/reservations', icon: Calendar },
  { title: '期限卡', path: '/period-cards', icon: Ticket },
  { title: '用户管理', path: '/users', icon: User },
  { title: '收款管理', path: '/receipts', icon: Wallet },
  {
    title: '门店 · 订座配置', icon: HomeFilled,
    children: [
      { title: '座位管理', path: '/seats' },
      { title: '价格管理', path: '/pricing' },
      { title: '预约规则', path: '/booking-setting' },
      { title: '营业日历', path: '/store-calendar' },
      { title: '蓝牙锁管理', path: '/locks' },
      { title: '开门记录', path: '/door-logs' },
      { title: '门店管理', path: '/stores' },
      { title: '收款账户', path: '/pay-accounts' },
    ],
  },
  {
    title: '套餐 · 团购', icon: Ticket,
    children: [
      { title: '小程序套餐', path: '/card-packages' },
      { title: '套餐购买', path: '/card-purchase-orders' },
      { title: '团购映射', path: '/deal-mappings' },
      { title: '兑换记录', path: '/exchange-records' },
      { title: '兑换规则', path: '/exchange-setting' },
      { title: '优惠券', path: '/coupons' },
    ],
  },
  {
    title: '营销 · 消息', icon: Bell,
    children: [
      { title: '首页活动', path: '/banners' },
      { title: '消息公告', path: '/announcements' },
      { title: '站内消息', path: '/notifications' },
      { title: '联系店长', path: '/contact-setting' },
    ],
  },
  {
    title: '资产 · 学习助手', icon: Reading,
    children: [
      { title: '钱包流水', path: '/wallet-logs' },
      { title: '积分流水', path: '/point-logs' },
      { title: '邀请记录', path: '/invites' },
      { title: '学习数据', path: '/study-data' },
      { title: 'AI 使用统计', path: '/assistant-usage' },
      { title: 'AI 知识库', path: '/knowledge' },
      { title: '错题本', path: '/wrongbook' },
    ],
  },
  {
    title: '上岸集市', icon: ShoppingBag,
    children: [
      { title: '内容审核', path: '/market-listings' },
      { title: '举报·分类·限制', path: '/market-ops' },
    ],
  },
  {
    title: '系统', icon: Setting,
    children: [
      { title: '系统状态', path: '/system-status' },
      { title: '操作日志', path: '/operation-logs' },
      { title: '管理员', path: '/admins' },
    ],
  },
]

const menu = computed(() => {
  void adminSessionTick.value
  return allMenu
    .map((item) => {
      if (!item.children) {
        return canAccessPath(item.path!) ? item : null
      }
      const children = item.children.filter((c) => canAccessPath(c.path))
      if (!children.length) return null
      return { ...item, children }
    })
    .filter(Boolean) as typeof allMenu
})

const mobileTabs = computed(() => {
  void adminSessionTick.value
  const candidates = [
    { label: '总览', path: '/dashboard', icon: TrendCharts },
    { label: '占座', path: '/live-board', icon: Monitor },
    { label: '订单', path: '/reservations', icon: Calendar },
    { label: '收款', path: '/receipts', icon: Wallet },
    { label: '用户', path: '/users', icon: User },
  ]
  return candidates.filter((t) => canAccessPath(t.path)).slice(0, 4)
})

// ============ 面包屑 ============
const pathIndex = computed(() => {
  const idx = new Map<string, { group: string; page: string; icon?: any }>()
  for (const m of menu.value as any[]) {
    if (m.path) idx.set(m.path, { group: '总览', page: m.title, icon: m.icon })
    for (const c of m.children || []) idx.set(c.path, { group: m.title, page: c.title, icon: m.icon })
  }
  return idx
})
const crumb = computed(() => pathIndex.value.get(route.path) || { group: '', page: '页面' })

// ============ 实时运营提醒 ============
type NotifyItem = { id: string; title: string; time: string; kind: 'warn' | 'info'; icon: any; link: string }
const rawNotifications = ref<NotifyItem[]>([])
const dismissedNotifyIds = ref(new Set<string>())
const notifications = computed(() => rawNotifications.value.filter((n) => !dismissedNotifyIds.value.has(n.id)))
const notifyCount = computed(() => notifications.value.length)

async function loadNotifications(resetDismissed = false) {
  if (resetDismissed) dismissedNotifyIds.value = new Set()
  const params = workingStoreParams()
  const [todosRes, alertsRes, refundRes] = await Promise.allSettled([
    http.get('/admin/stats/todos', { params }),
    http.get('/admin/locks/alerts', { params }),
    http.get('/admin/reservations', { params: { ...params, refund_pending: true, page: 1, page_size: 1 } }),
  ])
  const todos = todosRes.status === 'fulfilled' ? (todosRes.value.data || {}) : {}
  const lockAlerts = alertsRes.status === 'fulfilled' && Array.isArray(alertsRes.value.data) ? alertsRes.value.data : []
  const refundTotal = refundRes.status === 'fulfilled' ? Number(refundRes.value.data?.total || 0) : 0

  const items: NotifyItem[] = []
  const batteryCount = Math.max(Number(todos.unread_battery_alerts || 0), lockAlerts.length)
  if (batteryCount > 0) {
    items.push({
      id: `low_battery:${batteryCount}`,
      title: `有 ${batteryCount} 条门锁低电量告警`,
      time: '请尽快检查并更换电池',
      kind: 'warn',
      icon: Warning,
      link: '/locks',
    })
  }
  const pendingRefunds = Number(todos.pending_refunds ?? refundTotal)
  if (pendingRefunds > 0) {
    items.push({
      id: `pending_refunds:${pendingRefunds}`,
      title: `有 ${pendingRefunds} 笔退款待确认`,
      time: '点击前往预约订单重试或核对',
      kind: 'warn',
      icon: Wallet,
      link: '/reservations?pay_status=refund_pending',
    })
  }
  const unpaidOrders = Number(todos.unpaid_orders || 0)
  if (unpaidOrders > 0) {
    items.push({
      id: `unpaid_orders:${unpaidOrders}`,
      title: `有 ${unpaidOrders} 笔待付款订单`,
      time: '预约提交但未支付',
      kind: 'info',
      icon: Ticket,
      link: '/reservations?pay_status=0',
    })
  }
  const pendingDeals = Number(todos.pending_deal_mappings || 0)
  if (pendingDeals > 0) {
    items.push({
      id: `pending_deals:${pendingDeals}`,
      title: `有 ${pendingDeals} 个团购还没设置发什么卡`,
      time: '设置好之前顾客兑换不了',
      kind: 'info',
      icon: Setting,
      link: '/deal-mappings',
    })
  }
  const incompleteStores = Array.isArray(todos.incomplete_seat_stores) ? todos.incomplete_seat_stores.length : 0
  if (incompleteStores > 0) {
    items.push({
      id: `incomplete_seats:${incompleteStores}`,
      title: `有 ${incompleteStores} 家门店座位未配置完整`,
      time: '前往座位管理补全布局',
      kind: 'warn',
      icon: Warning,
      link: '/seats',
    })
  }
  rawNotifications.value = items
}

function clearNotify() {
  dismissedNotifyIds.value = new Set(rawNotifications.value.map((n) => n.id))
  ElMessage.success('已忽略当前提醒')
}
function onNotify(n: NotifyItem) {
  router.push(n.link)
}

// ============ 用户操作 ============
function onUserAction(cmd: string) {
  if (cmd === 'logout') { clearAdminSession(); router.push('/login'); return }
  if (cmd === 'landing') { router.push('/landing'); return }
  if (cmd === 'profile' || cmd === 'password') ElMessage.info('功能开发中，请稍候')
}

// ============ 顶栏快捷办理 ============
async function onQuickAction(cmd: string) {
  if (cmd === 'book') {
    router.push({ path: '/reservations', query: { create: '1' } })
    return
  }
  if (cmd === 'issue_card') {
    router.push({ path: '/period-cards', query: { issue: '1' } })
    return
  }
  if (cmd === 'receipt') {
    router.push({ path: '/receipts' })
    return
  }
  if (cmd === 'unlock_door') {
    try {
      const res = await http.get('/admin/locks', { params: workingStoreParams() })
      const activeLocks = (res.data || []).filter((l: any) => l.status === 1)
      if (!activeLocks.length) {
        ElMessage.warning('当前门店暂无启用的门锁')
        return
      }
      const target = activeLocks[0]
      await ElMessageBox.confirm(
        `确定远程打开「${target.lock_name || `门锁 #${target.id}`}」吗？`,
        '远程开大门',
        { type: 'warning', confirmButtonText: '确认开门', cancelButtonText: '取消' },
      )
      const unlockRes = await http.post(`/admin/locks/${target.id}/remote-unlock`)
      ElMessage.success(unlockRes.message || '已远程开门')
    } catch (e: any) {
      if (e === 'cancel' || e === 'close') return
      ElMessage.error(e?.response?.data?.detail || e?.message || '远程开门失败')
    }
  }
}

// ============ 全局万能搜索（页面 + 学员 + 订单 + 券码） ============
const globalSearching = ref(false)
const searchUsersRes = ref<any[]>([])
const searchOrdersRes = ref<any[]>([])
const searchExchangesRes = ref<any[]>([])
let searchTimer: number | undefined

function openSearch() {
  searchOpen.value = true
  searchQuery.value = ''
  searchUsersRes.value = []
  searchOrdersRes.value = []
  searchExchangesRes.value = []
}

watch(searchQuery, (val) => {
  if (searchTimer) window.clearTimeout(searchTimer)
  const q = val.trim()
  if (q.length < 2) {
    searchUsersRes.value = []
    searchOrdersRes.value = []
    searchExchangesRes.value = []
    globalSearching.value = false
    return
  }
  searchTimer = window.setTimeout(async () => {
    globalSearching.value = true
    const storeParams = workingStoreParams()
    try {
      const [uRes, oRes, eRes] = await Promise.allSettled([
        canAccessPath('/users') ? http.get('/admin/users', { params: { keyword: q, page: 1, page_size: 5 } }) : Promise.resolve(null),
        canAccessPath('/reservations') ? http.get('/admin/reservations', { params: { ...storeParams, keyword: q, page: 1, page_size: 5 } }) : Promise.resolve(null),
        canAccessPath('/exchange-records') ? http.get('/admin/exchange-records', { params: { ...storeParams, keyword: q, page: 1, page_size: 5 } }) : Promise.resolve(null),
      ])
      if (searchQuery.value.trim() !== q) return
      searchUsersRes.value = uRes.status === 'fulfilled' && uRes.value ? (uRes.value.data?.items || []) : []
      searchOrdersRes.value = oRes.status === 'fulfilled' && oRes.value ? (oRes.value.data?.items || []) : []
      searchExchangesRes.value = eRes.status === 'fulfilled' && eRes.value ? (eRes.value.data?.items || []) : []
    } finally {
      if (searchQuery.value.trim() === q) globalSearching.value = false
    }
  }, 260)
})

function pickGlobalUser(u: any) {
  searchOpen.value = false
  openUserDrawer(u.id, 'cards')
}
function pickGlobalOrder(o: any) {
  searchOpen.value = false
  router.push({ path: '/reservations', query: { keyword: o.order_no } })
}
function pickGlobalExchange(ex: any) {
  searchOpen.value = false
  router.push({ path: '/exchange-records', query: { keyword: ex.coupon_code || '' } })
}

const allPages = computed(() => {
  const out: any[] = []
  for (const m of menu.value) {
    if (m.path) out.push({ path: m.path, title: m.title, group: '总览', icon: m.icon })
    for (const c of m.children || []) out.push({ path: c.path, title: c.title, group: m.title, icon: m.icon })
  }
  return out
})
const filteredPages = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return allPages.value.slice(0, 8)
  return allPages.value.filter(p =>
    p.title.toLowerCase().includes(q) || p.group.toLowerCase().includes(q) || p.path.includes(q)
  ).slice(0, 12)
})
function gotoRoute(path: string) { router.push(path); searchOpen.value = false }

function onKey(e: KeyboardEvent) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openSearch() }
  if (e.key === 'Escape' && searchOpen.value) searchOpen.value = false
}
async function refreshSessionPermissions() {
  try {
    const res = await http.get('/admin/me')
    if (Array.isArray(res.data?.permissions)) {
      setAdminPermissions(res.data.permissions)
    }
  } catch {
    /* keep cached permissions */
  }
}

let stopWorkingStoreSync: (() => void) | undefined
onMounted(() => {
  window.addEventListener('keydown', onKey)
  stopWorkingStoreSync = onWorkingStoreChange((id) => {
    workingStore.value = id || 0
    void loadNotifications(true)
  })
  void loadStoreOptions()
  void refreshSessionPermissions()
  void loadNotifications(true)
})
onUnmounted(() => {
  window.removeEventListener('keydown', onKey)
  stopWorkingStoreSync?.()
})
</script>

<style scoped>
.shell {
  display: grid;
  grid-template-columns: 240px 1fr;
  height: 100vh;
  height: 100dvh;
  background: var(--surface-2);
  transition: grid-template-columns 0.25s cubic-bezier(0.16, 1, 0.3, 1);
}
.shell.collapsed { grid-template-columns: 68px 1fr; }

.drawer-mask {
  display: none;
}

.store-switch {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-right: 4px;
}
.store-select {
  width: 168px;
}
.store-switch-label {
  font-size: 12px;
  color: #8a8b93;
  white-space: nowrap;
}
.store-switch--locked .store-locked-name {
  font-size: 13px;
  font-weight: 600;
  color: #16171d;
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ============ 侧栏 ============ */
.aside {
  position: relative;
  background: #14161a;
  color: #d0d1d6;
  display: flex; flex-direction: column;
  overflow: hidden;
  border-right: 1px solid rgba(255,255,255,0.05);
}

.brand {
  display: flex; align-items: center; gap: 12px;
  padding: 20px 18px 20px;
  border-bottom: 1px solid rgba(255,255,255,0.05);
  flex-shrink: 0;
}
.brand-mark {
  width: 36px; height: 36px; border-radius: 10px;
  background: linear-gradient(135deg, #FFD000, #ffb400);
  color: #1a1a1a; font-weight: 700; font-size: 18px;
  display: flex; align-items: center; justify-content: center;
  box-shadow: 0 6px 20px rgba(255, 208, 0, 0.35);
  flex-shrink: 0;
}
.brand-text b { display: block; font-size: 14px; color: #f5f5f7; font-weight: 600; letter-spacing: 0.5px; }
.brand-text span { display: block; font-size: 11px; color: #7a7b83; letter-spacing: 0.5px; margin-top: 2px; }

.aside-scroll { flex: 1; overflow-y: auto; padding: 12px 10px; }
.aside-scroll::-webkit-scrollbar-thumb { background: rgba(255,255,255,0.08); }

/* Menu deep overrides */
:deep(.el-menu--collapse) { width: 48px; }
:deep(.nav.el-menu) { background: transparent; }
:deep(.nav .el-menu-item),
:deep(.nav .el-sub-menu__title) {
  color: #9a9ba3 !important;
  border-radius: 10px;
  margin-bottom: 2px;
  height: 40px !important;
  line-height: 40px !important;
  font-size: 13.5px;
  transition: background 0.2s, color 0.2s;
}
:deep(.nav .el-menu-item:hover),
:deep(.nav .el-sub-menu__title:hover) {
  background: rgba(255,255,255,0.04) !important;
  color: #f5f5f7 !important;
}
:deep(.nav .el-menu-item.is-active) {
  background: linear-gradient(90deg, rgba(255, 208, 0, 0.12), rgba(255, 208, 0, 0.02)) !important;
  color: #FFD000 !important;
  font-weight: 500;
  box-shadow: inset 3px 0 0 #FFD000;
}
:deep(.nav .el-sub-menu.is-active .el-sub-menu__title) { color: #f5f5f7 !important; }
:deep(.nav .el-sub-menu .el-menu-item) { padding-left: 44px !important; height: 34px !important; line-height: 34px !important; font-size: 13px; }
:deep(.nav .el-icon) { color: inherit !important; }
:deep(.nav .el-menu-item.is-active .el-icon) { color: #FFD000 !important; }
.sub-dot {
  display: inline-block; width: 5px; height: 5px; border-radius: 50%;
  background: currentColor; opacity: 0.35; margin-right: 10px;
}
:deep(.nav .el-menu-item.is-active .sub-dot) { opacity: 1; }

.collapse-btn {
  border: 0; margin: 0;
  background: rgba(255,255,255,0.04);
  color: #9a9ba3;
  padding: 12px 0;
  cursor: pointer;
  border-top: 1px solid rgba(255,255,255,0.05);
  transition: background 0.2s, color 0.2s;
  font-size: 14px;
}
.collapse-btn:hover { background: rgba(255, 208, 0, 0.08); color: #FFD000; }

/* ============ 主内容 ============ */
.main { display: flex; flex-direction: column; min-width: 0; overflow: hidden; }

.topbar {
  display: flex; justify-content: space-between; align-items: center;
  padding: 0 24px; height: 60px;
  background: rgba(255,255,255,0.85);
  backdrop-filter: blur(20px);
  border-bottom: 1px solid var(--line);
  flex-shrink: 0;
}
.tl, .tr { display: flex; align-items: center; gap: 12px; }

.crumb { display: flex; align-items: center; gap: 8px; font-size: 13px; }
.c-group { color: var(--muted); font-weight: 500; }
.c-sep { font-size: 10px; color: #c0c1c9; }
.c-page { color: var(--ink); font-weight: 600; font-size: 14px; }

.icon-btn {
  background: transparent; border: 0; padding: 8px;
  width: 36px; height: 36px; border-radius: 10px;
  color: var(--ink-3); cursor: pointer;
  display: inline-flex; align-items: center; justify-content: center;
  position: relative;
  transition: background 0.2s;
}
.icon-btn:hover { background: var(--surface-3); color: var(--ink); }
.mobile-only { display: none; }

.notify-dot {
  position: absolute; top: 5px; right: 5px;
  min-width: 16px; height: 16px; padding: 0 4px;
  border-radius: 999px;
  background: #ef4444; color: #fff;
  font-size: 10px; font-weight: 600;
  display: inline-flex; align-items: center; justify-content: center;
  border: 2px solid #fff;
}

.search-btn {
  display: inline-flex; align-items: center; gap: 8px;
  padding: 8px 12px; border-radius: 10px;
  background: var(--surface-3); border: 1px solid var(--line);
  color: var(--muted); font-size: 13px; cursor: pointer;
  min-width: 240px;
  transition: background 0.2s, border-color 0.2s;
}
.search-btn:hover { background: #fff; border-color: var(--line-2); color: var(--ink-3); }
.search-btn span { flex: 1; text-align: left; }
.search-btn kbd, .cmdk-input kbd {
  padding: 2px 6px; font-size: 11px; font-family: inherit;
  background: #fff; border: 1px solid var(--line); border-radius: 6px;
  color: var(--muted); letter-spacing: 0.3px;
  box-shadow: 0 1px 0 var(--line);
}

.user-chip {
  display: inline-flex; align-items: center; gap: 8px;
  padding: 6px 10px 6px 6px; border-radius: 999px;
  background: var(--surface-3); border: 1px solid var(--line);
  cursor: pointer; transition: border-color 0.2s;
}
.user-chip:hover { border-color: var(--line-2); }
.avatar {
  width: 26px; height: 26px; border-radius: 50%;
  background: linear-gradient(135deg, #FFD000, #ffb400);
  color: var(--brand-fg); font-weight: 700; font-size: 12px;
  display: inline-flex; align-items: center; justify-content: center;
}
.uname { font-size: 13px; color: var(--ink); font-weight: 500; }

/* ============ 通知面板 ============ */
.notify-panel { padding: 4px; }
.np-head { display: flex; justify-content: space-between; align-items: center; padding: 8px 12px 12px; border-bottom: 1px solid var(--line); }
.np-head b { color: var(--ink); font-size: 14px; }
.np-head a { color: var(--muted); font-size: 12px; cursor: pointer; }
.np-head a:hover { color: var(--brand-hover); }
.np-list { padding: 6px 0; max-height: 320px; overflow: auto; }
.np-item {
  display: flex; gap: 10px; padding: 10px 12px; border-radius: 8px; cursor: pointer;
  transition: background 0.2s;
}
.np-item:hover { background: var(--surface-3); }
.np-icon {
  width: 32px; height: 32px; border-radius: 8px; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center; font-size: 15px;
}
.np-icon.warn { background: rgba(240, 165, 0, 0.15); color: var(--warn); }
.np-icon.info { background: rgba(99, 102, 241, 0.15); color: #6366f1; }
.np-item b { display: block; font-size: 13px; color: var(--ink); font-weight: 500; margin-bottom: 2px; }
.np-item i { font-style: normal; font-size: 11.5px; color: var(--muted); }
.np-empty { padding: 32px 16px; text-align: center; color: var(--muted); font-size: 13px; }

/* ============ 命令面板 ============ */
:global(.cmdk-dialog .el-dialog__header) { padding: 0 !important; border: none !important; }
:global(.cmdk-dialog .el-dialog__body) { padding: 0 !important; }
.cmdk-input {
  display: flex; align-items: center; gap: 10px;
  padding: 16px 20px; border-bottom: 1px solid var(--line);
}
.cmdk-input input {
  flex: 1; border: 0; outline: 0; background: transparent;
  font-size: 15px; color: var(--ink); font-family: inherit;
}
.cmdk-input input::placeholder { color: var(--muted); }
.cmdk-list { padding: 8px; max-height: 60vh; overflow: auto; }
.cmdk-group { padding: 8px 12px 4px; font-size: 11px; color: var(--muted); letter-spacing: 0.5px; text-transform: uppercase; font-weight: 600; }
.cmdk-row {
  display: flex; gap: 12px; align-items: center;
  padding: 10px 12px; border-radius: 10px; cursor: pointer;
  transition: background 0.15s;
}
.cmdk-row:hover { background: var(--surface-3); }
.cmdk-row > .el-icon:first-child {
  width: 32px; height: 32px; border-radius: 8px; flex-shrink: 0;
  background: var(--surface-3); color: var(--ink-3);
  display: inline-flex; align-items: center; justify-content: center; font-size: 15px;
}
.cmdk-row div { flex: 1; }
.cmdk-row b { display: block; font-size: 14px; color: var(--ink); font-weight: 500; }
.cmdk-row i { font-style: normal; font-size: 12px; color: var(--muted); }
.cmdk-row .row-chev { color: var(--muted); font-size: 12px; }
.cmdk-empty { padding: 32px 16px; text-align: center; color: var(--muted); font-size: 13px; }

/* ============ 内容区 ============ */
.content { flex: 1; min-height: 0; overflow: auto; padding: 20px 24px; -webkit-overflow-scrolling: touch; }

.drawer-close {
  margin-left: auto;
  background: rgba(255,255,255,0.08);
  border: 0;
  color: #d0d1d6;
  width: 32px;
  height: 32px;
  border-radius: 8px;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}
.aside-store {
  padding: 12px 16px;
  border-bottom: 1px solid rgba(255,255,255,0.06);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.aside-store-label {
  font-size: 11px;
  color: #8a8b93;
}
.aside-store-locked {
  font-size: 13px;
  font-weight: 600;
  color: #f5f5f7;
}
.mobile-tabbar {
  display: none;
}

/* ============ 顶栏快捷办理按钮 & 万能搜索 ============ */
.quick-act-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 12px;
  border: 0;
  border-radius: 8px;
  background: #14161a;
  color: #ffd000;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: opacity 0.15s, transform 0.15s;
}
.quick-act-btn:hover { opacity: 0.9; transform: translateY(-1px); }
.cmdk-sub { font-size: 12px; color: #909399; font-weight: 400; margin-left: 4px; }

/* ============ 响应式 ============ */
@media (max-width: 768px) {
  .shell { grid-template-columns: 1fr !important; }
  .desktop-only { display: none !important; }
  .drawer-mask {
    display: block;
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.45);
    z-index: 999;
    animation: fade-in 0.2s ease;
  }
  .aside {
    position: fixed; top: 0; left: 0; bottom: 0; width: 272px; max-width: 82vw; z-index: 1000;
    transform: translateX(-100%);
    transition: transform 0.25s ease;
    padding-bottom: env(safe-area-inset-bottom);
  }
  .shell.drawer .aside { transform: translateX(0); box-shadow: 20px 0 60px rgba(0,0,0,0.3); }
  @keyframes fade-in { from { opacity: 0 } to { opacity: 1 } }

  .mobile-only { display: inline-flex; }
  .topbar {
    padding: 0 10px;
    height: 52px;
    gap: 6px;
  }
  .tl {
    gap: 4px;
    min-width: 0;
    flex: 1;
  }
  .tr {
    gap: 4px;
    flex-shrink: 0;
  }
  .crumb {
    min-width: 0;
    overflow: hidden;
  }
  .c-group, .c-sep { display: none; }
  .c-page {
    font-size: 15px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .store-switch {
    margin-right: 0;
  }
  .store-switch-label { display: none; }
  .store-select { width: 104px; }
  .store-switch--locked { display: none; }
  .icon-btn { width: 34px; height: 34px; padding: 6px; }
  .search-btn { min-width: 0; width: 34px; height: 34px; padding: 0; justify-content: center; }
  .search-btn span, .search-btn kbd { display: none; }
  .quick-act-btn { width: 34px; height: 34px; padding: 0; justify-content: center; }
  .quick-act-btn span { display: none; }
  .user-chip { padding: 3px 6px 3px 3px; gap: 4px; }
  .uname { display: none; }

  .content {
    padding: 12px 12px calc(72px + env(safe-area-inset-bottom));
  }

  .mobile-tabbar {
    display: flex;
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 900;
    background: rgba(255, 255, 255, 0.96);
    backdrop-filter: blur(16px);
    border-top: 1px solid var(--line);
    padding: 6px 4px calc(6px + env(safe-area-inset-bottom));
    justify-content: space-around;
    align-items: center;
  }
  .tab-item {
    flex: 1;
    border: 0;
    background: transparent;
    color: var(--ink-3);
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 3px;
    padding: 4px 0;
    font-size: 11px;
    font-weight: 500;
    cursor: pointer;
    min-width: 0;
  }
  .tab-item .el-icon {
    font-size: 20px;
  }
  .tab-item.active {
    color: #b88200;
    font-weight: 600;
  }
}
</style>
