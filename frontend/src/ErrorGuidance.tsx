type Props = {
  error: string
  summary?: string
  suggestions?: string[]
  retryable?: boolean
}

export default function ErrorGuidance({ error, summary, suggestions = [], retryable }: Props) {
  return <div className="error-guidance" role="alert">
    <b>生成失败：{summary || '请检查节点参数和输入内容'}</b>
    {suggestions.length > 0 && <div className="error-guidance-actions">
      <span>修改建议</span>
      <ol>{suggestions.map((suggestion, index) => <li key={index}>{suggestion}</li>)}</ol>
    </div>}
    {retryable === false && <small>请先按建议修改，再重跑本节点。</small>}
    <details>
      <summary>查看原始错误</summary>
      <pre>{error}</pre>
    </details>
  </div>
}
