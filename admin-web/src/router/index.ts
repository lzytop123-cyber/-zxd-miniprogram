import { createRouter, createWebHistory } from 'vue-router'
import { canAccessRoute, firstAccessiblePath, getAdminToken } from '../utils/adminAuth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: () => import('../views/Login.vue') },
    { path: '/landing', component: () => import('../views/Landing.vue') },
    {
      path: '/',
      component: () => import('../layouts/AdminLayout.vue'),
      redirect: '/dashboard',
      children: [
        { path: 'dashboard', component: () => import('../views/Dashboard.vue') },
        { path: 'receipts', component: () => import('../views/Receipts.vue') },
        { path: 'live-board', component: () => import('../views/LiveBoard.vue') },
        { path: 'stores', component: () => import('../views/Stores.vue') },
        { path: 'pay-accounts', component: () => import('../views/PayAccounts.vue') },
        { path: 'pricing', component: () => import('../views/Pricing.vue') },
        { path: 'booking-setting', component: () => import('../views/BookingSetting.vue') },
        { path: 'seats', component: () => import('../views/Seats.vue') },
        { path: 'reservations', component: () => import('../views/Reservations.vue') },
        { path: 'card-packages', component: () => import('../views/CardPackages.vue') },
        { path: 'card-purchase-orders', component: () => import('../views/CardPurchaseOrders.vue') },
        { path: 'users', component: () => import('../views/Users.vue') },
        { path: 'period-cards', component: () => import('../views/PeriodCards.vue') },
        { path: 'exchange-records', component: () => import('../views/ExchangeRecords.vue') },
        { path: 'exchange-setting', component: () => import('../views/ExchangeSetting.vue') },
        { path: 'wallet-logs', component: () => import('../views/WalletLogs.vue') },
        { path: 'study-data', component: () => import('../views/StudyData.vue') },
        { path: 'assistant-usage', component: () => import('../views/AssistantUsage.vue') },
        { path: 'knowledge', component: () => import('../views/Knowledge.vue') },
        { path: 'wrongbook', component: () => import('../views/Wrongbook.vue') },
        { path: 'system-status', component: () => import('../views/SystemStatus.vue') },
        { path: 'banners', component: () => import('../views/Banners.vue') },
        { path: 'announcements', component: () => import('../views/Announcements.vue') },
        { path: 'notifications', component: () => import('../views/Notifications.vue') },
        { path: 'contact-setting', component: () => import('../views/ContactSetting.vue') },
        { path: 'store-calendar', component: () => import('../views/StoreCalendar.vue') },
        { path: 'operation-logs', component: () => import('../views/OperationLogs.vue') },
        { path: 'point-logs', component: () => import('../views/PointLogs.vue') },
        { path: 'invites', component: () => import('../views/Invites.vue') },
        { path: 'admins', component: () => import('../views/Admins.vue') },
        { path: 'locks', component: () => import('../views/Locks.vue') },
        { path: 'door-logs', component: () => import('../views/DoorLogs.vue') },
        { path: 'deal-mappings', component: () => import('../views/DealMappings.vue') },
        { path: 'coupons', component: () => import('../views/Coupons.vue') },
        { path: 'market-listings', component: () => import('../views/market/Listings.vue') },
        { path: 'market-ops', component: () => import('../views/market/Ops.vue') },
      ],
    },
  ],
})

const PUBLIC = new Set(['/login', '/landing'])
router.beforeEach(async (to) => {
  const token = getAdminToken()
  if (!PUBLIC.has(to.path) && !token) return '/login'
  if (token && !PUBLIC.has(to.path)) {
    const path = to.path.split('?')[0]
    if (!canAccessRoute(path)) {
      const fallback = firstAccessiblePath()
      if (path !== fallback) return fallback
    }
  }
})

export default router
