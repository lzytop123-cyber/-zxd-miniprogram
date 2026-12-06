function hourlyAllowsMultiUse(card) {
  if (!card) return false
  const type = card.card_type || card.bill_type
  if (type !== 'hourly') return false
  if (typeof card.allow_multi_use === 'boolean') return card.allow_multi_use
  if (card.allow_multi_use === 0 || card.allow_multi_use === 1) return Boolean(card.allow_multi_use)
  if (card.total_hours != null) return Number(card.total_hours) >= 50
  if (Number(card.remaining_hours) >= 50) return true
  const name = card.card_name || card.name || card.label || ''
  return name.includes('50') && name.includes('小时')
}

/** @deprecated 使用 hourlyAllowsMultiUse */
function hourlyAllowsPartialUse(card) {
  return hourlyAllowsMultiUse(card)
}

function hourlyRuleText(card) {
  if (hourlyAllowsMultiUse(card)) {
    return '按实际时长扣减，可多次预约'
  }
  const h = card.remaining_hours != null ? card.remaining_hours : ''
  return `可约 ≤${h} 小时，一次性核销`
}

function hourlyDetailLines(card) {
  if (hourlyAllowsMultiUse(card)) {
    return [
      '按实际预约时长扣减',
      '有效期内可多次使用',
    ]
  }
  return [
    '可少于卡面时长（如 4h 卡约 3h）',
    '完成预约后一次性核销',
  ]
}

function dailyPassDays(card) {
  if (card.daily_pass_days != null) return Number(card.daily_pass_days)
  if (card.total_sessions != null && Number(card.total_sessions) > 1) {
    return Number(card.total_sessions)
  }
  if (!card.start_date || !card.end_date) return 1
  const span = Math.floor(
    (new Date(`${card.end_date}T00:00:00`) - new Date(`${card.start_date}T00:00:00`)) / 86400000
  ) + 1
  if (span <= 7) return span
  return 1
}

function dailyRuleText(card) {
  const span = dailyPassDays(card)
  if (span > 1 && card.start_date && card.end_date) {
    const window = Math.floor(
      (new Date(`${card.end_date}T00:00:00`) - new Date(`${card.start_date}T00:00:00`)) / 86400000
    ) + 1
    if (window > 7) {
      return `${window} 天内须预约连续 ${span} 天`
    }
    return `连续 ${span} 天不限时，须一次约满 ${card.start_date} 至 ${card.end_date}`
  }
  return RULE_LINES.daily
}

function dailyDetailLines(card) {
  const span = dailyPassDays(card)
  if (span > 1) {
    return [
      '兑换即开卡，连续自然日有效',
      `须一次预约连续 ${span} 天（不可拆分）`,
      '完成预约后该卡核销',
    ]
  }
  return CARD_DETAIL_LINES.daily
}

const TYPE_LABELS = {
  daily: '天卡',
  weekly: '周卡',
  monthly: '月卡',
  quarterly: '季卡',
  session: '次卡',
  hourly: '小时卡',
  night_monthly: '夜读月卡',
}

const {
  OFFICE_NIGHT_USAGE_RULE,
  OFFICE_NIGHT_BOOKING_HINT,
  nightWindowForDate,
  compareClock,
  clampClock: clampNightClock,
} = require('./storeHours')

function isOfficeNightMonthlyCard(card) {
  if (!card) return false
  if (card.card_type === 'night_monthly') return true
  if (card.usage_rule) return true
  if (card.card_type !== 'monthly') return false
  const name = String(card.card_name || '').replace(/\s/g, '')
  if (name.includes('上班族') || name.includes('晚自习') || name.includes('夜读')) return true
  return !!(card.daily_start)
}

function normalizeNightBookingTimes(dateStr, startClock, endClock) {
  const win = nightWindowForDate(dateStr)
  let start = clampNightClock(startClock, win.start, win.end)
  let end = clampNightClock(endClock, win.start, win.end)
  if (compareClock(end, start) <= 0) {
    end = win.end
    if (compareClock(end, start) <= 0) start = win.start
  }
  return {
    startClock: start,
    endClock: end,
    nightHint: `${win.label}可选 ${win.start}-${win.end}`,
  }
}

function validateNightBookingTimes(dateStr, startClock, endClock) {
  const win = nightWindowForDate(dateStr)
  if (compareClock(startClock, win.start) < 0) {
    return `${win.label}开始时间不能早于 ${win.start}`
  }
  if (compareClock(startClock, win.end) > 0) {
    return `${win.label}开始时间不能晚于 ${win.end}`
  }
  if (compareClock(endClock, win.start) < 0) {
    return `${win.label}结束时间不能早于 ${win.start}`
  }
  if (compareClock(endClock, win.end) > 0) {
    return `${win.label}结束时间不能晚于 ${win.end}`
  }
  if (compareClock(endClock, startClock) <= 0) {
    return '结束时间须晚于开始时间'
  }
  return ''
}

const RULE_LINES = {
  daily: '效期内预约一次即核销',
  weekly: '效期内须一次预约连续 7 天',
  monthly: '效期内须一次预约连续 30 天',
  quarterly: '效期内预约一次即核销',
  session: '按自然日扣次',
  hourly: '可约不超过卡面时长，一次性核销',
  night_monthly: '效期内须一次预约连续 30 天',
}

const CARD_DETAIL_LINES = {
  daily: [
    '兑换或购买后即时开卡',
    '全天不限时，预约一次即核销',
  ],
  weekly: [
    '兑换即开卡，效期见卡面日期',
    '效期内须一次预约连续 7 天',
  ],
  monthly: [
    '兑换即开卡，效期见卡面日期',
    '效期内须一次预约连续 30 天',
  ],
  quarterly: [
    '连续90个自然日有效',
    '90天内预约一次即核销',
  ],
  session: [
    '按自然日扣次',
    '有效期内可多次预约',
  ],
  hourly: [
    '可少于卡面时长',
    '完成预约后一次性核销',
  ],
  night_monthly: [
    OFFICE_NIGHT_USAGE_RULE,
    '预约时选「夜读」，须一次约满连续 30 天',
  ],
}

const PKG_CATEGORY_TABS = [
  { key: 'all', label: '全部' },
  { key: 'hourly', label: '小时卡', types: ['hourly'] },
  { key: 'session', label: '次卡', types: ['session'] },
  { key: 'duration', label: '期限卡', types: ['daily', 'weekly', 'monthly', 'quarterly'] },
  { key: 'night', label: '夜读', types: ['night_monthly'] },
]

const PKG_HINTS = {
  hourly: { tag: '按小时抵扣', rule: '按小时选座预约抵扣' },
  daily: { tag: '单日全天', rule: '全天不限时，用一次即核销' },
  weekly: { tag: '效期见卡面', rule: '效期内须一次预约连续 7 天' },
  monthly: { tag: '效期见卡面', rule: '效期内须一次预约连续 30 天' },
  quarterly: { tag: '90天连约', rule: '效期内须一次预约连续 90 天' },
  session: { tag: '按次扣减', rule: '按自然日扣次，连选N天扣N次' },
  night_monthly: { tag: '30天夜读', rule: '效期内须连续 30 天 · ' + OFFICE_NIGHT_USAGE_RULE },
}

const MONTHLY_CARD_USE_DAYS = 180

function officeNightPassDays(card) {
  if (!isOfficeNightMonthlyCard(card)) return 0
  if (card.total_sessions != null && Number(card.total_sessions) > 1) {
    return Number(card.total_sessions)
  }
  return 30
}

function inferPassDaysFromCardName(name) {
  const text = String(name || '').replace(/\s/g, '').replace(/　/g, '')
  if (/双月|两个月|2个月/.test(text)) return 60
  const monthMatch = text.match(/(\d+)个?月/)
  if (monthMatch) return Number(monthMatch[1]) * 30
  const weekMatch = text.match(/(\d+)个?周/)
  if (weekMatch) return Number(weekMatch[1]) * 7
  const dayMatch = text.match(/(\d+)天/)
  if (dayMatch && Number(dayMatch[1]) > 1) return Number(dayMatch[1])
  return 0
}

function faceValidityDays(card) {
  if (!card) return null
  if (card.face_validity_days != null) return Number(card.face_validity_days)
  if (card.start_date && card.end_date) {
    const s = new Date(`${card.start_date}T00:00:00`)
    const e = new Date(`${card.end_date}T00:00:00`)
    return Math.floor((e - s) / 86400000) + 1
  }
  const displayType = resolveCardType(card)
  const fallback = CARD_FACE_VALIDITY_DAYS[displayType]
  return typeof fallback === 'number' ? fallback : null
}

function periodPassRuleText(card, billType) {
  const span = periodPassSpan(billType || cardBillTypeForBooking(card), card)
  const faceDays = faceValidityDays(card)
  const faceHint = faceDays ? `卡面效期 ${faceDays} 天` : '效期内'
  if (!span) return ''
  const durationLabel = formatPassDurationLabel(span)
  return durationLabel
    ? `${faceHint}，${durationLabel}须一次约满`
    : `${faceHint}，须连续 ${span} 天`
}

function formatPassDurationLabel(span) {
  const days = Number(span) || 0
  if (days >= 30 && days % 30 === 0) return `连续${days / 30}个月`
  if (days > 0) return `连续${days}天`
  return ''
}

function monthlyPassDays(card) {
  if (!card || card.card_type !== 'monthly') return 0
  if (isOfficeNightMonthlyCard(card)) return 0
  if (card.period_pass_days != null && Number(card.period_pass_days) > 0) {
    return Number(card.period_pass_days)
  }
  if (card.total_sessions != null && Number(card.total_sessions) > 1) {
    return Number(card.total_sessions)
  }
  const inferred = inferPassDaysFromCardName(card.card_name)
  if (inferred) return inferred
  return 30
}

function quarterlyPassDays(card) {
  if (!card || card.card_type !== 'quarterly') return 0
  if (card.period_pass_days != null && Number(card.period_pass_days) > 0) {
    return Number(card.period_pass_days)
  }
  if (card.total_sessions != null && Number(card.total_sessions) > 1) {
    return Number(card.total_sessions)
  }
  const inferred = inferPassDaysFromCardName(card.card_name)
  if (inferred) return inferred
  return 90
}

function periodPassSpan(billType, card) {
  if (card) {
    if (card.period_pass_days != null && Number(card.period_pass_days) > 0) {
      return Number(card.period_pass_days)
    }
    if (billType === 'weekly') return weeklyPassDays(card)
    if (billType === 'monthly') return monthlyPassDays(card)
    if (billType === 'quarterly') return quarterlyPassDays(card)
    if (billType === 'night') return officeNightPassDays(card)
  }
  if (billType === 'weekly') return 7
  if (billType === 'monthly') return 30
  if (billType === 'quarterly') return 90
  return 0
}

function weeklyPassDays(card) {
  if (!card || card.card_type !== 'weekly') return 0
  if (card.period_pass_days != null && Number(card.period_pass_days) > 0) {
    return Number(card.period_pass_days)
  }
  if (card.total_sessions != null && Number(card.total_sessions) > 1) {
    return Number(card.total_sessions)
  }
  const inferred = inferPassDaysFromCardName(card.card_name)
  if (inferred) return inferred
  return 7
}

function cardValidUntil(card) {
  return (card && card.end_date) || ''
}

/** 预约开始日须在卡面效期内。 */
function withinCardValidity(card, startIso) {
  if (!card) return false
  const start = startIso.slice(0, 10)
  if (card.start_date && start < card.start_date) return false
  if (card.end_date && start > card.end_date) return false
  return true
}

/** @deprecated 使用 cardValidUntil */
function monthlyCardUseDeadline(card) {
  return cardValidUntil(card)
}

/** @deprecated 使用 withinCardValidity */
function withinMonthlyCardUseWindow(card, startIso) {
  return withinCardValidity(card, startIso)
}

const PERIOD_PASS_TYPES = new Set(['daily', 'weekly', 'monthly', 'quarterly', 'night_monthly'])

/** 卡面效期天数（兑换后），与 pricing valid_days（预约跨度）不同 */
const CARD_FACE_VALIDITY_DAYS = {
  daily: 90,
  weekly: 90,
  monthly: 180,
  quarterly: 180,
  night_monthly: 90,
  session: { 10: 90, 30: 360, _default: 90 },
}

function isPeriodPassCard(card) {
  return PERIOD_PASS_TYPES.has(resolveCardType(card))
}

function todayDateStr() {
  const d = new Date()
  const pad = (n) => (n < 10 ? '0' + n : '' + n)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function validityDaysRemaining(card) {
  if (!card || !card.end_date) return null
  if (card.validity_days_remaining != null) return Number(card.validity_days_remaining)
  const t = new Date(`${todayDateStr()}T00:00:00`)
  const e = new Date(`${card.end_date}T00:00:00`)
  return Math.floor((e - t) / 86400000)
}

function formatValidityRange(card) {
  if (card.validity_range) return card.validity_range
  if (card.start_date && card.end_date) return `${card.start_date} ~ ${card.end_date}`
  if (card.end_date) return `至 ${card.end_date}`
  if (card.start_date) return `${card.start_date} 起`
  return ''
}

function formatValidityRemain(card) {
  const left = validityDaysRemaining(card)
  if (left == null) return { text: '', urgent: false }
  if (left < 0) return { text: '已过期', urgent: true }
  if (left === 0) return { text: '今日到期', urgent: true }
  if (isPeriodPassCard(card)) {
    if (left <= 7) return { text: `${left} 天后到期`, urgent: true }
    return { text: '', urgent: false }
  }
  if (left <= 7) return { text: `剩 ${left} 天`, urgent: true }
  return { text: `剩 ${left} 天`, urgent: false }
}

function resolveCardType(card) {
  if (!card) return ''
  if (isOfficeNightMonthlyCard(card)) return 'night_monthly'
  return card.card_type
}

function cardRuleText(card) {
  const displayType = resolveCardType(card)
  if (displayType === 'hourly') return hourlyRuleText(card)
  if (displayType === 'daily') return dailyRuleText(card)
  if (displayType === 'weekly') {
    const span = weeklyPassDays(card)
    return span ? `效期内须一次预约连续 ${span} 天` : RULE_LINES.weekly
  }
  if (displayType === 'monthly') {
    const span = monthlyPassDays(card)
    const faceDays = faceValidityDays(card)
    if (span) {
      return faceDays
        ? `卡面效期 ${faceDays} 天，须连续 ${span} 天`
        : `须连续 ${span} 天`
    }
    return RULE_LINES.monthly
  }
  if (displayType === 'quarterly') {
    const span = quarterlyPassDays(card)
    return span > 1 ? `效期内须一次预约连续 ${span} 天` : RULE_LINES.quarterly
  }
  if (displayType === 'night_monthly') {
    const span = officeNightPassDays(card)
    return span ? `效期内须一次预约连续 ${span} 天` : RULE_LINES.night_monthly
  }
  return RULE_LINES[displayType] || ''
}

function formatValidity(card) {
  const range = formatValidityRange(card)
  const { text: remain } = formatValidityRemain(card)
  if (range && remain) return `效期 ${range} · ${remain}`
  if (range) {
    return isPeriodPassCard(card) ? `效期 ${range} · 待预约` : `效期 ${range}`
  }
  return remain
}

/** 紧凑展示：顶部 chip、预约提示 */
function formatValidityShort(card) {
  const range = formatValidityRange(card)
  const { text: remain } = formatValidityRemain(card)
  if (remain) return remain
  if (range) {
    if (isPeriodPassCard(card) && card.end_date) return `效期至 ${card.end_date}`
    return range
  }
  return ''
}

/** 预约页关联卡提示：卡名 + 效期 + 可选后缀 */
function cardValidityHint(card, suffix) {
  if (!card) return suffix || ''
  const c = card.validityRangeText != null ? card : formatCard(card)
  const name = c.card_name ? `「${c.card_name}」` : ''
  const base = c.validityRangeText ? `效期 ${c.validityRangeText}` : (c.validityText || '')
  const parts = [name, base].filter(Boolean)
  if (c.validityRemainUrgent && c.validityRemainText) {
    parts.push(c.validityRemainText)
  }
  if (suffix) parts.push(suffix)
  return parts.join('，')
}

function formatRemain(card) {
  if (card.remaining_sessions != null) return `剩余 ${card.remaining_sessions} 次`
  if (card.remaining_hours != null) return `剩余 ${card.remaining_hours} 小时`
  return ''
}

function isCardUsable(card) {
  if (card.card_type === 'hourly') return Number(card.remaining_hours) > 0
  if (card.card_type === 'session') return Number(card.remaining_sessions) > 0
  return true
}

function cardBillTypeForBooking(card) {
  if (!card) return ''
  if (card.displayType === 'night_monthly' || card.card_type === 'night_monthly') return 'night'
  if (isOfficeNightMonthlyCard(card)) return 'night'
  if (card.card_type === 'hourly') return 'hourly'
  if (card.card_type === 'session') return 'session'
  if (card.card_type === 'daily') return 'daily'
  if (['weekly', 'monthly', 'quarterly'].includes(card.card_type)) return card.card_type
  return card.card_type || ''
}

function formatCardSourcePrefix(card) {
  if (!card || !card.source) return ''
  if (card.source === 'meituan') return '美团'
  if (card.source === 'douyin') return '抖音'
  if (card.source === 'purchase') return ''
  return ''
}

function formatCard(card) {
  const displayType = resolveCardType(card)
  const ruleText = cardRuleText(card)
  const span = displayType === 'daily' ? dailyPassDays(card) : 0
  const validityRangeText = formatValidityRange(card)
  const { text: validityRemainText, urgent: validityRemainUrgent } = formatValidityRemain(card)
  const validityText = formatValidity(card)
  const validityShort = formatValidityShort(card)
  const remainText = formatRemain(card)
  const sourcePrefix = formatCardSourcePrefix(card)
  let chipMeta = (displayType === 'hourly' || displayType === 'session')
    ? (remainText || validityShort || ruleText)
    : (validityShort || ruleText)
  if (sourcePrefix && chipMeta) chipMeta = `${sourcePrefix} · ${chipMeta}`
  else if (sourcePrefix && !chipMeta) chipMeta = sourcePrefix
  return {
    ...card,
    displayType,
    typeLabel: span > 1 ? `${span}天卡` : (TYPE_LABELS[displayType] || TYPE_LABELS[card.card_type] || '期限卡'),
    validityRangeText,
    validityRemainText,
    validityRemainUrgent,
    validityText,
    validityShort,
    remainText,
    ruleText,
    chipMeta,
    hourlyMultiUse: displayType === 'hourly' ? hourlyAllowsMultiUse(card) : false,
  }
}

function periodDetailLines(card) {
  const displayType = resolveCardType(card)
  if (displayType === 'weekly') {
    return [
      '兑换即开卡，效期见卡面日期',
      periodPassRuleText(card, 'weekly') || RULE_LINES.weekly,
    ]
  }
  if (displayType === 'monthly') {
    return [
      '兑换即开卡，效期见卡面日期',
      periodPassRuleText(card, 'monthly') || RULE_LINES.monthly,
    ]
  }
  if (displayType === 'quarterly') {
    return [
      '兑换即开卡，效期见卡面日期',
      periodPassRuleText(card, 'quarterly') || RULE_LINES.quarterly,
    ]
  }
  if (displayType === 'night_monthly') {
    const span = officeNightPassDays(card)
    return [
      OFFICE_NIGHT_USAGE_RULE,
      span
        ? `预约时选「夜读」，须一次约满连续 ${span} 天`
        : RULE_LINES.night_monthly,
    ]
  }
  return []
}

function buildCardDetail(card) {
  const displayType = resolveCardType(card)
  const lines = displayType === 'hourly'
    ? [...hourlyDetailLines(card)]
    : displayType === 'daily'
      ? [...dailyDetailLines(card)]
      : ['weekly', 'monthly', 'quarterly', 'night_monthly'].includes(displayType)
        ? [...periodDetailLines(card)]
        : [...(CARD_DETAIL_LINES[displayType] || CARD_DETAIL_LINES[card.card_type] || [])]
  if (card.validityRangeText) {
    lines.unshift(`效期 ${card.validityRangeText}`)
  } else if (card.validityText) {
    lines.unshift(card.validityText)
  }
  if (card.validityRemainText) lines.unshift(card.validityRemainText)
  if (card.remainText) lines.unshift(card.remainText)
  if (card.daily_start) lines.push(`可用时段：${card.daily_start} 起`)
  if (isOfficeNightMonthlyCard(card)) {
    lines.push(OFFICE_NIGHT_USAGE_RULE)
  }
  return {
    mode: 'owned',
    title: card.card_name || card.typeLabel,
    subtitle: card.typeLabel,
    lines,
  }
}

function formatPriceText(val) {
  const num = Number(val)
  if (!Number.isFinite(num)) return '0'
  return num % 1 === 0 ? String(num) : num.toFixed(2)
}

function formatUnitPrice(val) {
  const num = Number(val)
  if (!Number.isFinite(num) || num <= 0) return ''
  const rounded = Math.round(num * 100) / 100
  if (rounded % 1 === 0) return String(rounded)
  if ((rounded * 10) % 1 === 0) return rounded.toFixed(1)
  return rounded.toFixed(2)
}

function packageFaceValidityDays(item) {
  if (item.package_id != null && item.valid_days != null && Number(item.valid_days) > 0) {
    return Number(item.valid_days)
  }
  const billType = item.card_type || item.bill_type
  if (billType === 'hourly') {
    const h = Number(item.hours || item.quota_value || 0)
    return h >= 50 ? 180 : 90
  }
  if (billType === 'session') {
    const count = item.session_count || item.quota_value || item.valid_days || 10
    const map = CARD_FACE_VALIDITY_DAYS.session
    return map[count] || map._default
  }
  if (billType === 'daily') {
    const days = Number(item.pass_days || item.quota_value || 1)
    return days > 1 ? 15 : CARD_FACE_VALIDITY_DAYS.daily
  }
  return CARD_FACE_VALIDITY_DAYS[billType] || null
}

function enrichPackage(item) {
  const cardType = item.card_type || item.bill_type
  const hint = PKG_HINTS[cardType] || {}
  const faceDays = packageFaceValidityDays(item)
  const quota = Number(item.quota_value || item.hours || item.session_count || item.pass_days || 0)
  const multiUse = cardType === 'hourly' ? hourlyAllowsMultiUse(item) : false
  const priceNum = Number(item.price)
  let tag = hint.tag
  let defaultRule = hint.rule || '购买后进「我的期限卡」'
  let unitPriceText = ''
  let quotaSummary = ''
  let modeSummary = ''

  if (cardType === 'hourly') {
    const h = Number(item.hours || quota || 4)
    const parts = [`${h}小时`]
    if (faceDays) parts.push(`${faceDays}天效期`)
    parts.push(multiUse ? '可分次' : '一次性核销')
    tag = parts.join(' · ')
    defaultRule = multiUse
      ? '按实际预约时长扣减，有效期内可多次使用'
      : `可约 ≤${h} 小时，预约完成一次性核销`
    const unit = formatUnitPrice(priceNum / h)
    if (unit) unitPriceText = `约 ¥${unit}/小时`
    quotaSummary = `${h}小时`
    modeSummary = multiUse ? '可分次扣减' : '一次性核销'
  } else if (cardType === 'session') {
    const count = Number(item.session_count || quota || item.valid_days || 10)
    tag = faceDays ? `含${count}次 · ${faceDays}天效期` : `含 ${count} 次`
    const unit = formatUnitPrice(priceNum / count)
    if (unit) unitPriceText = `约 ¥${unit}/次`
    quotaSummary = `${count}次`
    modeSummary = '按日扣次'
  } else if (cardType === 'daily') {
    const days = Number(item.pass_days || quota || 1)
    if (days > 1) {
      tag = faceDays ? `连续${days}天 · ${faceDays}天效期` : `连续 ${days} 天`
      defaultRule = `效期内须一次预约连续 ${days} 天（不可拆分）`
      const unit = formatUnitPrice(priceNum / days)
      if (unit) unitPriceText = `约 ¥${unit}/天`
      quotaSummary = `连续${days}天`
      modeSummary = '连续约满'
    } else {
      tag = faceDays ? `单日全天 · ${faceDays}天效期` : hint.tag
      unitPriceText = '单日全天'
      quotaSummary = '1天全天'
      modeSummary = '单次核销'
    }
  } else if (['weekly', 'monthly', 'quarterly', 'night_monthly'].includes(cardType)) {
    const fallbackSpan = cardType === 'weekly' ? 7 : cardType === 'quarterly' ? 90 : 30
    const span = Number(item.pass_days || quota || fallbackSpan)
    const parts = []
    if (span > 0) parts.push(`连续${span}天`)
    if (faceDays) parts.push(`${faceDays}天效期`)
    if (parts.length) tag = parts.join(' · ')
    if (span > 0) {
      defaultRule = cardType === 'night_monthly'
        ? `效期内须连续 ${span} 天 · ${OFFICE_NIGHT_USAGE_RULE}`
        : `效期内须一次预约连续 ${span} 天`
      const unit = formatUnitPrice(priceNum / span)
      if (unit) unitPriceText = `约 ¥${unit}/天`
      quotaSummary = `连续${span}天`
    }
    modeSummary = cardType === 'night_monthly' ? '夜读+周末' : '连续约满'
  } else if (faceDays) {
    tag = `${faceDays}天效期`
  }

  const priceText = formatPriceText(item.price)
  const origNum = item.original_price != null ? Number(item.original_price) : null
  const originalPriceText = origNum != null && origNum > priceNum ? formatPriceText(origNum) : ''
  const ruleText = item.remark || defaultRule
  const pkgId = item.id || item.package_id || item.pricing_rule_id
  const badgeText = item.badge || ''
  let badgeTone = 'green'
  if (cardType === 'night_monthly') badgeTone = 'night'
  else if (cardType === 'session' || /体验|推荐|冲刺|打卡|特惠/.test(badgeText)) badgeTone = 'amber'

  return {
    ...item,
    id: pkgId,
    package_id: item.package_id || pkgId,
    card_type: cardType,
    bill_type: item.bill_type || cardType,
    label: item.name || item.label || TYPE_LABELS[cardType] || '套餐卡',
    badgeText,
    badgeTone,
    isFeatured: Boolean(item.is_featured),
    tagText: tag || '',
    ruleText,
    priceText,
    originalPriceText,
    unitPriceText,
    quotaSummary: quotaSummary || TYPE_LABELS[cardType] || '套餐权益',
    validSummary: faceDays ? `${faceDays}天` : '见卡面',
    modeSummary: modeSummary || '效期内可用',
    hourlyMultiUse: multiUse,
  }
}

function buildPackageDetail(pkg) {
  const cardType = pkg.card_type || pkg.bill_type
  const lines = []
  const faceDays = packageFaceValidityDays(pkg)
  if (faceDays) {
    lines.push(`购买后 ${faceDays} 天效期内可预约使用`)
  } else if (pkg.tagText) {
    lines.push(pkg.tagText)
  }

  if (cardType === 'hourly') {
    const h = Number(pkg.hours || pkg.quota_value || 4)
    if (hourlyAllowsMultiUse(pkg)) {
      lines.push(`共含 ${h} 小时学习时长，支持多次预约按实际时长扣减`)
    } else {
      lines.push(`含 ${h} 小时时长，可约 ≤${h} 小时，预约完成一次性核销`)
    }
  } else if (cardType === 'session') {
    const count = Number(pkg.session_count || pkg.quota_value || 10)
    lines.push(`共含 ${count} 次，按自然日扣次，有效期内可多次预约`)
  } else if (cardType === 'daily') {
    const days = Number(pkg.pass_days || pkg.quota_value || 1)
    if (days > 1) {
      lines.push(`须一次预约连续 ${days} 天（不可拆分），预约后该卡核销`)
    } else {
      lines.push('全天不限时，效期内预约一次即核销')
    }
  } else if (cardType === 'night_monthly') {
    const span = Number(pkg.pass_days || pkg.quota_value || 30)
    lines.push(OFFICE_NIGHT_USAGE_RULE)
    lines.push(`预约时选「夜读」，须一次约满连续 ${span} 天`)
  } else if (['weekly', 'monthly', 'quarterly'].includes(cardType)) {
    const span = Number(pkg.pass_days || pkg.quota_value || (cardType === 'weekly' ? 7 : cardType === 'monthly' ? 30 : 90))
    lines.push(`效期内须一次预约连续 ${span} 天，预约后该卡核销`)
  } else {
    lines.push(...(CARD_DETAIL_LINES[cardType] || []))
  }

  if (pkg.remark) lines.push(pkg.remark)
  lines.push('购买成功后自动存入「我的期限卡」')

  return {
    mode: 'buy',
    id: pkg.id || pkg.package_id || pkg.pricing_rule_id,
    package_id: pkg.package_id || pkg.id,
    title: pkg.label || pkg.name,
    subtitle: `¥${pkg.priceText}`,
    originalPriceText: pkg.originalPriceText || '',
    unitPriceText: pkg.unitPriceText || '',
    quotaSummary: pkg.quotaSummary || '',
    validSummary: pkg.validSummary || (faceDays ? `${faceDays}天` : '见卡面'),
    modeSummary: pkg.modeSummary || '',
    lines,
    card_type: cardType,
    bill_type: pkg.bill_type || cardType,
    hours: pkg.hours || (cardType === 'hourly' ? Number(pkg.quota_value || 0) : null),
    allow_multi_use: cardType === 'hourly' ? hourlyAllowsMultiUse(pkg) : null,
    priceText: pkg.priceText,
  }
}

function filterPackages(packages, tabKey) {
  const tab = PKG_CATEGORY_TABS.find((t) => t.key === tabKey) || PKG_CATEGORY_TABS[0]
  if (tab.key === 'all') return packages
  return packages.filter((p) => tab.types.includes(p.card_type || p.bill_type))
}

module.exports = {
  TYPE_LABELS,
  PKG_CATEGORY_TABS,
  OFFICE_NIGHT_USAGE_RULE,
  OFFICE_NIGHT_BOOKING_HINT,
  formatCard,
  formatValidity,
  formatValidityShort,
  cardValidityHint,
  validityDaysRemaining,
  isCardUsable,
  isOfficeNightMonthlyCard,
  cardBillTypeForBooking,
  officeNightPassDays,
  monthlyPassDays,
  weeklyPassDays,
  quarterlyPassDays,
  periodPassSpan,
  faceValidityDays,
  periodPassRuleText,
  formatPassDurationLabel,
  cardValidUntil,
  withinCardValidity,
  monthlyCardUseDeadline,
  withinMonthlyCardUseWindow,
  MONTHLY_CARD_USE_DAYS,
  nightWindowForDate,
  normalizeNightBookingTimes,
  validateNightBookingTimes,
  hourlyAllowsMultiUse,
  hourlyAllowsPartialUse,
  dailyPassDays,
  enrichPackage,
  filterPackages,
  buildCardDetail,
  buildPackageDetail,
}
