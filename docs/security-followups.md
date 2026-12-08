# 安全待办

这里记「已经知道、但这一轮没做完」的事。每条写清现状、为什么当时没做、以及
做什么算完成——不写"以后优化"这种没法验收的话。

## 安全

| 事项 | 现状 | 未做的原因 | 完成标准 |
| --- | --- | --- | --- |
| CSP 保留 `unsafe-inline` / `unsafe-eval` | `net/settings.py` 的 `SECURE_CSP`；Vue 用的是含模板编译器的完整版（`new Function`），模板里有内联 `<script>` 与 style 属性 | 去内联要改全部模板，换 runtime-only 要重写组件；两者都会在改动当天把页面弄白，收益只是「XSS 能在页内执行」，而外域脚本与数据外发已经被 `default-src 'self'` + `connect-src 'self'` 挡住 | 模板去内联后收成 nonce，或在部署说明里明确这是有意取舍（现在写在 settings.py 的注释与本表） |
| AI 配额依赖 Redis | `ai_assistant/throttle.py` 在缓存不可用时一律放行 | 放行的方向是"不影响正常使用"，比误拒更可接受 | Redis 不可用时按本地计数降级，或启动检查里明确告警 |
| AI 出口地址不判定私网 | `clean_base_url` 只收 http/https 并禁止跟随重定向 | 这是内网系统，AI 网关通常就在内网自建，拒绝私网等于挡掉主用法 | 若哪天要开放给外部用户，再加「仅允许白名单网段」的开关 |
