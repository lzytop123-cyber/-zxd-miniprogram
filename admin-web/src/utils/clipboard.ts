import { ElMessage } from 'element-plus'

export async function copyText(text: string | number | null | undefined, label = '内容') {
  const value = String(text ?? '').trim()
  if (!value) return
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value)
    } else {
      const ta = document.createElement('textarea')
      ta.value = value
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    ElMessage.success(`${label}已复制：${value}`)
  } catch {
    ElMessage.error(`复制${label}失败`)
  }
}
