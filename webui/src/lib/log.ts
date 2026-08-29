import type { ResearchEvent } from '../composables/useResearch'

export type LogEntry =
  | { kind: 'plan'; questions: string[] }
  | { kind: 'turn'; iteration: number; tools: string[]; content?: string }
  | { kind: 'tool'; name: string; args?: string; summary?: string; ok?: boolean; iteration: number }
  | { kind: 'compact'; saved: number; cut: number; kept: number }
  | { kind: 'info'; text: string }
  | { kind: 'error'; text: string }

/** 把原始事件序列整理成适合展示的日志：tool_result 配对到最近的 tool_call 上。 */
export function buildLog(events: ResearchEvent[]): LogEntry[] {
  const log: LogEntry[] = []
  let lastTool: LogEntry & { kind: 'tool' } | null = null

  for (const ev of events) {
    switch (ev.type) {
      case 'plan_loaded':
        log.push({ kind: 'plan', questions: (ev.questions as string[]) || [] })
        break
      case 'assistant_turn': {
        const tools = (ev.tools as string[]) || []
        const content = ev.content as string | undefined
        log.push({ kind: 'turn', iteration: ev.iteration as number, tools, content })
        break
      }
      case 'tool_call': {
        const entry: LogEntry & { kind: 'tool' } = {
          kind: 'tool',
          name: ev.tool as string,
          args: ev.arguments as string,
          iteration: ev.iteration as number,
        }
        log.push(entry)
        lastTool = entry
        break
      }
      case 'tool_result': {
        const name = ev.tool as string
        if (lastTool && lastTool.name === name) {
          lastTool.summary = (ev.summary as string) || ''
          lastTool.ok = ev.ok as boolean
        } else {
          log.push({
            kind: 'tool',
            name,
            summary: (ev.summary as string) || '',
            ok: ev.ok as boolean,
            iteration: ev.iteration as number,
          })
        }
        lastTool = null
        break
      }
      case 'compact':
        log.push({
          kind: 'compact',
          saved: ev.saved_chars as number,
          cut: ev.cut_turns as number,
          kept: ev.kept_turns as number,
        })
        break
      case 'error':
        log.push({ kind: 'error', text: (ev.message as string) || '未知错误' })
        break
      case 'saved':
        log.push({ kind: 'info', text: `报告已保存：${(ev.path as string) || '(未保存)'}` })
        break
      case 'cancelled':
        log.push({ kind: 'info', text: '研究已取消' })
        break
      case 'end': {
        const elapsed = ev.elapsed_seconds as number
        const iters = ev.iterations as number
        log.push({ kind: 'info', text: `${ev.cancelled ? '取消' : '完成'}：${iters} 轮，用时 ${elapsed}s` })
        break
      }
      default:
        break
    }
  }
  return log
}
