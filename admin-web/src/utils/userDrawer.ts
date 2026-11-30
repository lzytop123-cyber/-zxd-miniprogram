import { reactive } from 'vue'

export type UserDrawerTab = 'cards' | 'orders' | 'exchanges' | 'balance'

export const userDrawerState = reactive<{
  visible: boolean
  userId: number | null
  tab: UserDrawerTab
  tick: number
}>({
  visible: false,
  userId: null,
  tab: 'cards',
  tick: 0,
})

export function openUserDrawer(userId: number | string | null | undefined, tab: UserDrawerTab = 'cards') {
  const id = Number(userId)
  if (!id || Number.isNaN(id)) return
  userDrawerState.userId = id
  userDrawerState.tab = tab
  userDrawerState.visible = true
  userDrawerState.tick += 1
}

export function closeUserDrawer() {
  userDrawerState.visible = false
}
