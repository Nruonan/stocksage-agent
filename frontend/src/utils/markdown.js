/**
 * Markdown → 安全 HTML：流式增量内容与最终内容共用同一渲染管线。
 * 表格、有序列表、多级标题、代码块、引用等全部交给 marked 处理，
 * 避免各组件自写简化规则导致流式输出露出原始标记。
 */
import { marked } from 'marked'
import DOMPurify from 'dompurify'

marked.setOptions({ gfm: true, breaks: true })

let linkHookReady = false

/** DOMPurify hook 全局注册一次即可：链接统一新窗口打开 */
function ensureLinkHook() {
  if (linkHookReady) return
  linkHookReady = true
  DOMPurify.addHook('afterSanitizeAttributes', (node) => {
    if (node.tagName === 'A') {
      node.setAttribute('target', '_blank')
      node.setAttribute('rel', 'noopener noreferrer')
    }
  })
}

export function renderMarkdown(text) {
  if (!text) return ''
  ensureLinkHook()
  return DOMPurify.sanitize(marked.parse(String(text)))
}
