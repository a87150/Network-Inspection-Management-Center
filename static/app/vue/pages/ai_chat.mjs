/* AI 助手：单用户单会话问答 + 「配置 API」「添加知识库条目」两个 Bootstrap 弹窗。
   历史/提问/清空/配置/知识库全走 /api/ai/ REST；X-CSRFToken 由 api.mjs 负责。 */
import { api, csrfToken } from '../api.mjs';

/* 配置回填：api_key 永远留空——只存密文，不回显。 */
function settingsFields(source) {
    const payload = source || {};
    return {
        name: payload.name || '',
        base_url: payload.base_url || '',
        api_key: '',
        chat_model: payload.chat_model || '',
        embed_model: payload.embed_model || '',
        rag_backend: ['hybrid', 'vector', 'keyword'].includes(payload.rag_backend) ? payload.rag_backend : 'hybrid',
        daily_questions: payload.daily_questions ?? 100,
        min_interval_seconds: payload.min_interval_seconds ?? 3,
        request_timeout: payload.request_timeout ?? 60,
                max_history: payload.max_history ?? 10,
                summary_trigger: payload.summary_trigger ?? 20,
                reasoning_effort: payload.reasoning_effort || '',
                models_text: payload.models_text || '',
        retrieval_max_distance: numberText(payload.retrieval_max_distance),
        keyword_max_distance: numberText(payload.keyword_max_distance),
    };
}

function numberText(value) {
    return typeof value === 'number' ? String(value) : '';
}

export default {
    delimiters: ['[[', ']]'],
    props: {
        // 由 ai_assistant/views.py 的 ai_bootstrap 注水；URL 默认值与 urls.py 一致。
        page: {type: Object, default: () => ({})},
        settings: {type: Object, default: () => ({})},
        is_admin: {type: Boolean, default: false},
        chat_url: {type: String, default: '/api/ai/chat/'},
        history_url: {type: String, default: '/api/ai/history/'},
        reset_url: {type: String, default: '/api/ai/reset/'},
        settings_url: {type: String, default: '/api/ai/settings/'},
        settings_save_url: {type: String, default: '/api/ai/settings/save/'},
        knowledge_url: {type: String, default: '/api/ai/knowledge/'},
        knowledge_add_url: {type: String, default: '/api/ai/knowledge/add/'},
        knowledge_import_url: {type: String, default: '/api/ai/knowledge/import/'},
    },
    data() {
        return {
        // 与后端 CATEGORY_CHOICES 一致；改这里要同步改 views.py。
        categories: ['设备手册', '故障案例', '模板说明', '告警规则', '巡检规范', '其他'],
            messages: [],
            usage: {prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, tokens_per_second: 0},
            draft: '',
            loading: false,
            sending: false,
            resetting: false,
            // 清空会删历史，点一次只是待确认，点第二次才真发请求。
            confirmReset: false,
            error: '',
            // 弹窗关掉后仍要看到的提示。
            pageMessage: '',
            flashTimer: 0,
            settingsForm: settingsFields(this.settings),
            hasApiKey: Boolean(this.settings && this.settings.has_api_key),
            settingsLoading: false,
            settingsSaving: false,
            settingsError: '',
            knowledge: {total: 0, embedded: 0},
            knowledgeLoading: false,
            knowledgeError: '',
            knowledgeForm: {title: '', category: '', content: ''},
        // 内置提供方：选中就自动填地址，省得每次手打。
        presets: [
            {name: 'DeepSeek', url: 'https://api.deepseek.com/v1'},
            {name: 'OpenAI', url: 'https://api.openai.com/v1'},
            {name: '阿里百炼', url: 'https://dashscope.aliyuncs.com/compatible-mode/v1'},
            {name: '本地 Ollama', url: 'http://127.0.0.1:11434/v1'},
        ],
        providerChoice: '',
        providers: [],
        // 取列表失败时单独说一句：列表本身要保留，不能让人以为配置丢了。
        providersError: '',
        probeQuery: '',
        probing: false,
        probeDone: false,
        probeError: '',
        probeHits: [],
            adding: false,
            addError: '',
            addMessage: '',
            importFile: null,
            importPreview: '',
            importName: '',
            importing: false,
            importError: '',
            importMessage: '',
            importSkipped: [],
        };
    },
    computed: {
        activeProviderId() {
            const current = this.providers.find((row) => row.is_active);
            return current ? current.id : '';
        },
        modelOptions() {
            // 优先用设置里填的可用模型；没填就退回当前这一个。
            const typed = (this.settingsForm.models_text || '')
                .split(/[,\n，]/)
                .map((line) => line.trim())
                .filter(Boolean);
            const list = typed.length ? typed : (this.settingsForm.chat_model ? [this.settingsForm.chat_model] : []);
            const current = this.settingsForm.chat_model;
            return current && !list.includes(current) ? [current].concat(list) : list;
        },
        canSend() {
            return this.draft.trim().length > 0 && !this.sending;
        },
        providerOptions() {
            // 已保存的几组排前面，内置预设单独一组，最后是自定义。
            return {
                saved: this.providers.map((row) => ({
                    value: 'saved:' + row.id,
                    label: row.name + (row.is_active ? '（当前生效）' : ''),
                })),
                builtin: this.presets.map((item) => ({
                    value: 'preset:' + item.name,
                    label: item.name,
                })),
            };
        },
        selectedSaved() {
            if (!this.providerChoice.startsWith('saved:')) return null;
            return this.providers.find((row) => 'saved:' + row.id === this.providerChoice) || null;
        },
    },
    mounted() {
        this.loadHistory();
        // 输入区的模型下拉需要当前值，进页面先拉一次设置（只读，不打知识库）。
        this.loadSettings({ silent: true });
        this.loadProviders();
        // 打开弹窗才拉配置与知识库现状：进页面不多打两个请求。
        const settingsModal = this.$refs.settingsModal;
        if (settingsModal) settingsModal.addEventListener('show.bs.modal', () => this.loadSettings());
        const knowledgeModal = this.$refs.knowledgeModal;
        if (knowledgeModal) knowledgeModal.addEventListener('show.bs.modal', () => this.loadKnowledge());
    },
    methods: {
        fmtTokens(value) {
            const number = Number(value) || 0;
            if (number >= 1000000) return (number / 1000000).toFixed(1) + 'M';
            if (number >= 1000) return (number / 1000).toFixed(1) + 'k';
            return String(number);
        },
        sourceLabel(source) {
            // 混合检索下不给距离：向量距离和关键词得分量纲不同，
            // 混在一个列表里显示会让人以为能横向比较。via 说明命中方式。
            const map = {vector: '语义命中', keyword: '字面命中', both: '两路命中'};
            const mark = map[source.via];
            return mark ? source.title + ' · ' + mark : source.title;
        },
        describe(failure, fallback) {
            if (failure && failure.status === 403) return '当前账号没有这个操作权限（403）。';
            return (failure && failure.message) || fallback;
        },
        flash(message) {
            this.pageMessage = message;
            window.clearTimeout(this.flashTimer);
            this.flashTimer = window.setTimeout(() => {
                this.pageMessage = '';
            }, 6000);
        },
        closeModal(name) {
            const element = this.$refs[name];
            if (!element || !window.bootstrap) return;
            window.bootstrap.Modal.getOrCreateInstance(element).hide();
        },
        async loadHistory() {
            this.loading = true;
            this.error = '';
            try {
                const payload = await api.get(this.history_url);
                this.messages = (payload && payload.messages) || [];
                this.usage = (payload && payload.usage) || {prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, tokens_per_second: 0};
                this.scrollToLatest();
            } catch (failure) {
                this.error = failure.message || '历史消息加载失败';
            } finally {
                this.loading = false;
            }
        },
        async send() {
            const message = this.draft.trim();
            if (!message || this.sending) return;
            this.sending = true;
            this.confirmReset = false;
            this.error = '';
            // 先挂本地气泡，等服务端回来再补回答；失败就撤掉并还原草稿。
            this.messages.push({role: 'user', content: message, blocked: false, sources: []});
            this.draft = '';
            this.scrollToLatest();
            try {
                const payload = await api.post(this.chat_url, {message});
                this.messages.push({
                    role: 'assistant',
                    content: payload.answer,
                    blocked: Boolean(payload.blocked),
                    sources: payload.sources || [],
                });
            } catch (failure) {
                this.messages.pop();
                this.draft = message;
                this.error = failure.message || '发送失败，请稍后重试';
            } finally {
                this.sending = false;
                this.scrollToLatest();
                this.focusInput();
            }
        },
        requestReset() {
            if (this.resetting || this.sending) return;
            if (!this.confirmReset) {
                this.confirmReset = true;
                return;
            }
            this.performReset();
        },
        async performReset() {
            this.resetting = true;
            this.error = '';
            try {
                await api.post(this.reset_url, {});
                this.messages = [];
            } catch (failure) {
                this.error = failure.message || '清空失败，请稍后重试';
            } finally {
                this.resetting = false;
                this.confirmReset = false;
                this.focusInput();
            }
        },
        async loadSettings(options) {
            this.loadProviders();
            const silent = Boolean(options && options.silent);
            if (!silent) this.settingsLoading = true;
            this.settingsError = '';
            try {
                const payload = await api.get(this.settings_url);
                this.settingsForm = settingsFields(payload);
                this.hasApiKey = Boolean(payload && payload.has_api_key);
            } catch (failure) {
                this.settingsError = this.describe(failure, '读取配置失败，请稍后重试。');
            } finally {
                if (!silent) this.settingsLoading = false;
            }
        },
        async saveSettings() {
            if (this.settingsSaving) return;
            this.settingsSaving = true;
            this.settingsError = '';
            try {
                // Chat 模型不在这里填，由输入区的下拉决定；没选过就取列表第一项。
                const fallbackModel = (this.settingsForm.models_text || '')
                    .split(/[,\n，]/).map((item) => item.trim()).filter(Boolean)[0] || '';
                const payload = await api.post(this.settings_save_url, {
                    name: this.settingsForm.name,
                    base_url: this.settingsForm.base_url,
                    api_key: this.settingsForm.api_key,
                    chat_model: this.settingsForm.chat_model || fallbackModel,
                    models_text: this.settingsForm.models_text,
                    embed_model: this.settingsForm.embed_model,
                    rag_backend: this.settingsForm.rag_backend,
                    retrieval_max_distance: this.settingsForm.retrieval_max_distance,
                    keyword_max_distance: this.settingsForm.keyword_max_distance,
                    max_history: this.settingsForm.max_history,
                    summary_trigger: this.settingsForm.summary_trigger,
                    daily_questions: this.settingsForm.daily_questions,
                    min_interval_seconds: this.settingsForm.min_interval_seconds,
                    request_timeout: this.settingsForm.request_timeout,
                    reasoning_effort: this.settingsForm.reasoning_effort,
                });
                this.settingsForm.api_key = '';
                this.hasApiKey = Boolean(payload && payload.has_api_key);
                await this.loadProviders();
                const active = this.providers.find((row) => row.is_active);
                this.providerChoice = active ? 'saved:' + active.id : '';
                this.closeModal('settingsModal');
                this.flash('已保存，立即生效');
            } catch (failure) {
                this.settingsError = this.describe(failure, '保存失败，请稍后重试。');
            } finally {
                this.settingsSaving = false;
            }
        },
        async loadKnowledge() {
            this.knowledgeLoading = true;
            this.knowledgeError = '';
            try {
                const payload = await api.get(this.knowledge_url);
                this.knowledge = {
                    total: Number(payload && payload.total) || 0,
                    embedded: Number(payload && payload.embedded) || 0,
                };
            } catch (failure) {
                this.knowledgeError = this.describe(failure, '读取知识库现状失败。');
            } finally {
                this.knowledgeLoading = false;
            }
        },
        async addKnowledge() {
            if (this.adding) return;
            const title = this.knowledgeForm.title.trim();
            const content = this.knowledgeForm.content.trim();
            this.addError = '';
            this.addMessage = '';
            if (!title || !content) {
                this.addError = '标题和内容都要填。';
                return;
            }
            this.adding = true;
            try {
                await api.post(this.knowledge_add_url, {
                    title,
                    content,
                    category: this.knowledgeForm.category.trim(),
                });
                this.knowledgeForm = {title: '', category: '', content: ''};
                this.addMessage = '已添加：' + title;
                this.loadKnowledge();
            } catch (failure) {
                this.addError = this.describe(failure, '保存失败，请稍后重试。');
            } finally {
                this.adding = false;
            }
        },
        /* ponytail: 逐行解析，字段里不支持换行。Excel 多行单元格粘进来会拆成多行，
           真需要时再上完整 CSV 状态机。 */
        splitCells(line) {
            const delimiter = line.includes('\t') ? '\t' : ',';
            const cells = [];
            let cell = '';
            let quoted = false;
            for (let index = 0; index < line.length; index += 1) {
                const char = line[index];
                if (quoted) {
                    if (char !== '"') {
                        cell += char;
                    } else if (line[index + 1] === '"') {
                        cell += '"';
                        index += 1;
                    } else {
                        quoted = false;
                    }
                    continue;
                }
                if (char === '"' && !cell.trim()) {
                    quoted = true;
                    continue;
                }
                if (char === delimiter) {
                    cells.push(cell);
                    cell = '';
                    continue;
                }
                cell += char;
            }
            cells.push(cell);
            return cells;
        },
        async applyProviderChoice() {
            const value = this.providerChoice;
            if (value.startsWith('saved:')) {
                const row = this.providers.find((item) => 'saved:' + item.id === value);
                if (!row) return;
                this.settingsForm.name = row.name;
                this.settingsForm.base_url = row.base_url;
                this.settingsForm.chat_model = row.chat_model;
                if (row.embed_model) this.settingsForm.embed_model = row.embed_model;
                this.hasApiKey = Boolean(row.has_key);
                // 保存写的是"当前生效那条"，不先激活会改到别人头上。
                if (!row.is_active) await this.activateProvider(row);
                return;
            }
            if (value.startsWith('preset:')) {
                const hit = this.presets.find((item) => item.name === value.slice(7));
                if (hit) this.settingsForm.base_url = hit.url;
                return;
            }
            this.settingsForm.base_url = '';
        },
        async removeSelectedProvider() {
            const row = this.selectedSaved;
            if (!row) return;
            /* 删除不可撤销，先问一句。这里用原生 confirm：这是 Vue 按钮不是表单提交，
               data-confirm-message 那套只对 form 生效。 */
            const label = row.name || row.base_url || '这组配置';
            if (!window.confirm(`删除「${label}」？删除后无法恢复。`)) return;
            await this.deleteProvider(row);
            this.providerChoice = '';
        },
        async clearApiKey() {
            try {
                await api.post(this.settings_save_url, {clear_api_key: true});
                this.hasApiKey = false;
                this.settingsForm.api_key = '';
            } catch (error) {
                this.settingsError = error.message || '清除失败';
            }
        },
        async switchProvider(event) {
            // 模板把这个 select 的 change 事件整条传进来：失败时要把下拉拨回去。
            const select = event && event.target ? event.target : null;
            const id = select ? select.value : String(event || '');
            if (!id) return;
            const previous = this.activeProviderId;
            try {
                await api.post('/api/ai/providers/activate/', {id});
                await this.loadProviders();
            } catch (error) {
                /* 这个 select 只有单向的 :value 绑定，DOM 的选中项是用户自己改的，
                   激活失败后不回滚，下拉就停在新选项上，而服务端生效的还是旧的那条：
                   界面和实际状态对不上，再选一次同一个值也不会再触发 change。 */
                if (select) select.value = String(previous);
                this.error = this.describe(error, '切换失败');
            }
        },
        async loadProviders() {
            try {
                const payload = await api.get('/api/ai/providers/');
                this.providers = (payload && payload.rows) || [];
                this.providersError = '';
            } catch (error) {
                /* 以前这里把 providers 清空，下拉退回「未配置」，用户看到的是
                   自己保存的服务不见了 —— 其实只是这一次请求失败。保留上一份
                   已知的列表，另外把失败说出来。 */
                this.providersError = this.describe(error, '模型服务列表读取失败，请刷新页面后重试。');
            }
        },
        async activateProvider(row) {
            try {
                await api.post('/api/ai/providers/activate/', {id: row.id});
                await this.loadProviders();
                await this.loadSettings({silent: true});
            } catch (error) {
                this.settingsError = error.message || '切换失败';
            }
        },
        async deleteProvider(row) {
            try {
                await api.post('/api/ai/providers/delete/', {id: row.id});
                await this.loadProviders();
                await this.loadSettings({silent: true});
            } catch (error) {
                this.settingsError = error.message || '删除失败';
            }
        },
        async runProbe() {
            const query = this.probeQuery.trim();
            if (!query || this.probing) return;
            this.probing = true;
            this.probeError = '';
            this.probeDone = false;
            this.probeHits = [];
            try {
                const payload = await api.post('/api/ai/retrieve_test/', {query});
                this.probeHits = (payload && payload.hits) || [];
                this.probeDone = true;
            } catch (failure) {
                this.probeError = this.describe(failure, '检索失败，请稍后重试。');
            } finally {
                this.probing = false;
            }
        },
        async persistModelChoice() {
            // 输入框里的两个下拉要立刻生效，不然选了不保存等于没选。
            try {
                await api.post(this.settings_save_url, {
                    chat_model: this.settingsForm.chat_model,
                    reasoning_effort: this.settingsForm.reasoning_effort,
                });
            } catch (error) {
                this.error = error.message || '模型选择保存失败';
            }
        },
        async onFilePicked(event) {
            const file = event.target.files && event.target.files[0];
            this.importError = '';
            this.importResult = null;
            if (!file) {
                this.importFile = null;
                this.importName = '';
                this.importPreview = '';
                return;
            }
            this.importFile = file;
            this.importName = file.name;
            try {
                // 只做预览：解析在服务端也做一遍，这里是为了让用户看到读到了什么。
                this.importPreview = await file.text();
            } catch (error) {
                this.importError = '读不了这个文件：' + error.message;
                this.importPreview = '';
            }
        },
        clearFile() {
            this.importFile = null;
            this.importName = '';
            this.importPreview = '';
            this.importError = '';
            this.importResult = null;
        },
        parseTable(text) {
            const lines = String(text || '')
                .replace(/\r\n?/g, '\n')
                .split('\n')
                .filter((line) => line.trim());
            const cells = lines.map((line) => this.splitCells(line));
            // 首行是表头（title / 标题 开头）就跳过。
            if (cells.length && /^(title|标题)/i.test((cells[0][0] || '').trim())) cells.shift();
            return cells.map((row) => ({
                title: (row[0] || '').trim(),
                content: (row[1] || '').trim(),
                category: (row[2] || '').trim(),
            }));
        },
        async runImport() {
            if (this.importing) return;
            if (!this.importFile) {
                this.importError = '先选一个 CSV 或 TXT 文件。';
                return;
            }
            this.importError = '';
            this.importMessage = '';
            this.importSkipped = [];
            this.importing = true;
            try {
                // 走 multipart：编码由服务端按 utf-8-sig / utf-8 / gb18030 依次试，
                // Excel 在中文 Windows 上导出的 CSV 是 GBK，前端猜编码只会猜错。
                const body = new FormData();
                body.append('file', this.importFile);
                const response = await fetch(this.knowledge_import_url, {
                    method: 'POST',
                    body,
                    credentials: 'same-origin',
                    headers: {'X-CSRFToken': csrfToken()},
                });
                const payload = await response.json().catch(() => ({}));
                if (!response.ok) {
                    throw new Error(payload.error || ('导入失败（' + response.status + '）'));
                }
                this.importMessage = '新增 ' + (Number(payload.created) || 0) + ' 条，跳过 '
                    + ((payload.skipped || []).length) + ' 条。';
                this.importSkipped = payload.skipped || [];
                this.clearFile();
                this.loadKnowledge();
            } catch (failure) {
                this.importError = failure.message || '导入失败，请稍后重试。';
            } finally {
                this.importing = false;
            }
        },
        scrollToLatest() {
            this.$nextTick(() => {
                const thread = this.$refs.thread;
                if (thread) thread.scrollTop = thread.scrollHeight;
            });
        },
        focusInput() {
            const input = this.$refs.input;
            if (input && !input.disabled) input.focus();
        },
    },
    template: `
    <div class="ai-chat">
        <p v-if="pageMessage" class="alert alert-success ai-chat__flash" role="status">[[ pageMessage ]]</p>

        <section class="card surface-card ai-chat__panel" aria-labelledby="ai-chat-panel-title">
            <div class="card-body ai-chat__panel-body">
                

                <p v-if="error" class="alert alert-danger ai-chat__error" role="alert">[[ error ]]</p>

                <div ref="thread" class="ai-chat__thread" role="log" aria-live="polite" aria-relevant="additions"
                     aria-label="对话记录" tabindex="0">
                    <p v-if="loading" class="ai-chat__empty">正在读取历史消息…</p>
                    <p v-else-if="!messages.length" class="ai-chat__empty">还没有对话。下面输入一个运维问题开始。</p>
                    <article v-for="(message, index) in messages" :key="index" class="ai-chat__bubble"
                             :class="[message.role === 'user' ? 'ai-chat__bubble--user' : 'ai-chat__bubble--assistant', {'is-blocked': message.blocked}]">
                        <p class="ai-chat__role">
                            <span>[[ message.role === 'user' ? '我' : 'AI 助手' ]]</span>
                            <span v-if="message.blocked" class="ai-chat__flag">已拦截</span>
                        </p>
                        <div class="ai-chat__content">[[ message.content ]]</div>
                        <ul v-if="message.sources && message.sources.length" class="ai-chat__sources" aria-label="参考来源">
                            <li v-for="(source, position) in message.sources" :key="position" class="ai-chat__source"
                                :title="sourceLabel(source)">[[ source.title ]]</li>
                        </ul>
                    </article>
                </div>

                <form class="ai-chat__composer" @submit.prevent="send">
                <label class="visually-hidden" for="ai-chat-input">提问内容</label>
                <textarea id="ai-chat-input" ref="input" class="ai-chat__input" rows="2" v-model="draft"
                          :disabled="sending" autocomplete="off"
                          placeholder="输入运维问题，Enter 发送，Shift+Enter 换行"
                          @keydown.enter.exact.prevent="send"></textarea>
                <div class="ai-chat__composer-bar">
                    <span class="ai-chat__stat">[[ messages.length ]] 条</span>
                    <span class="ai-chat__stat">[[ fmtTokens(usage.total_tokens) ]] tok</span>
                    <span class="ai-chat__stat" v-if="usage.tokens_per_second">[[ usage.tokens_per_second ]] tok/s</span>
                    <span class="ai-chat__stat" v-if="knowledge.total">知识库 [[ knowledge.total ]]</span>
                    <span class="ai-chat__spacer-fill"></span>
                    <span v-if="providersError" class="ai-chat__stat text-danger" role="status">[[ providersError ]]</span>
                    <select class="ai-chat__pill" :value="activeProviderId" title="切换模型服务"
                            @change="switchProvider($event)">
                        <option v-if="!providers.length" value="">未配置</option>
                        <option v-for="row in providers" :key="row.id" :value="row.id">
                            [[ row.name ]][[ row.chat_model ? ' · ' + row.chat_model : '' ]]
                        </option>
                    </select>
                    <select class="ai-chat__pill" v-model="settingsForm.reasoning_effort" title="思考模式"
                            @change="persistModelChoice">
                        <option value="">不思考</option>
                        <option value="low">思考 low</option>
                        <option value="medium">思考 medium</option>
                        <option value="high">思考 high</option>
                    </select>
                    <span class="ai-chat__spacer"></span>
                    <button class="ai-chat__send" type="submit" :disabled="!canSend">
                        [[ sending ? '…' : '发送' ]]
                    </button>
                </div>
            </form>
            </div>
        </section>

        <div v-if="is_admin" class="modal fade" id="aiSettingsModal" ref="settingsModal" tabindex="-1"
             aria-labelledby="aiSettingsModalLabel" aria-hidden="true">
            <div class="modal-dialog modal-dialog-centered modal-lg modal-dialog-scrollable modal-shell">
                <div class="modal-content modal-surface">
                    <div class="modal-header">
                        <h2 class="modal-title fs-5" id="aiSettingsModalLabel">配置 API</h2>
                        <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="关闭"></button>
                    </div>
                    <div class="modal-body modal-body--scroll">
                        <p v-if="settingsError" class="alert alert-danger" role="alert">[[ settingsError ]]</p>
                        <p v-if="settingsLoading" class="text-secondary" role="status">正在读取当前配置…</p>
                        <form id="ai-settings-form" @submit.prevent="saveSettings">
                            <div class="config-modal-grid">
                                <section class="config-section-card mb-3" aria-label="模型服务">
                                    <div class="config-section-heading">
                                        <span class="config-section-index">00</span>
                                        <div><h3>模型服务</h3><p>选一组已保存的，或选内置预设自动填地址。改完点底部保存。</p></div>
                                    </div>
                                    <div class="mb-3">
                                        <label class="form-label" for="ai-provider">提供方</label>
                                        <div class="d-flex gap-2">
                                            <select class="form-select" id="ai-provider" v-model="providerChoice" @change="applyProviderChoice">
                                                <option value="">自定义</option>
                                                <optgroup label="已保存的" v-if="providerOptions.saved.length">
                                                    <option v-for="item in providerOptions.saved" :key="item.value" :value="item.value">[[ item.label ]]</option>
                                                </optgroup>
                                                <optgroup label="内置">
                                                    <option v-for="item in providerOptions.builtin" :key="item.value" :value="item.value">[[ item.label ]]</option>
                                                </optgroup>
                                            </select>
                                            <button class="btn btn-outline-danger flex-shrink-0" type="button"
                                                    :disabled="!selectedSaved"
                                                    :title="selectedSaved ? '删除这组模型服务配置' : '先在上面的下拉里选一组已保存的配置'"
                                                    @click="removeSelectedProvider">删除</button>
                                        </div>
                                    </div>
                                    <div class="mb-3">
                                        <label class="form-label" for="ai-provider-name">服务名称</label>
                                        <input class="form-control" id="ai-provider-name" type="text" v-model.trim="settingsForm.name"
                                               placeholder="DeepSeek" autocomplete="off">
                                    </div>
                                    <div class="mb-3">
                                        <label class="form-label" for="ai-base-url">接口地址（Base URL）</label>
                                        <input class="form-control" id="ai-base-url" type="text" v-model.trim="settingsForm.base_url"
                                               placeholder="https://api.example.com/v1" autocomplete="off">
                                    </div>
                                    <div class="mb-3">
                                        <label class="form-label" for="ai-api-key">API Key（留空表示不修改）</label>
                                        <input class="form-control" id="ai-api-key" type="password" v-model="settingsForm.api_key"
                                               :placeholder="hasApiKey ? '已保存，留空表示不修改' : '粘贴密钥'"
                                               autocomplete="new-password">
                                        <p class="form-text mb-0" id="ai-api-key-help">
                                            只存密文，不回显。
                                            <span v-if="hasApiKey">当前已保存密钥。</span>
                                        </p>
                                    </div>
                                    <div class="mb-3">
                                        <label class="form-label" for="ai-models-text">模型名（逗号分隔）</label>
                                        <input class="form-control" id="ai-models-text" type="text"
                                               v-model="settingsForm.models_text"
                                               placeholder="deepseek-chat, deepseek-reasoner">
                                        <p class="form-text mb-0">聊天输入区的模型下拉就从这里取；选中哪个，哪个就生效。</p>
                                    </div>
                                    <div class="mb-3">
                                        <label class="form-label" for="ai-embed-model">Embedding 模型</label>
                                        <input class="form-control" id="ai-embed-model" type="text" v-model.trim="settingsForm.embed_model" autocomplete="off">
                                    </div>
                                    <button class="btn btn-sm btn-outline-secondary" type="button"
                                            :disabled="!hasApiKey" @click="clearApiKey">清除已存 Key</button>
                                </section>
                                <section class="config-section-card mb-3" aria-label="对话参数">
                                    <div class="config-section-heading">
                                        <span class="config-section-index">01</span>
                                        <div><h3>对话参数</h3><p>检索方式与阈值留空沿用环境变量；上下文压缩控制长对话带多少历史。</p></div>
                                    </div>
                                    <div class="row g-3 mb-3">
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-rag-backend">检索方式</label>
                                            <select class="form-select" id="ai-rag-backend" v-model="settingsForm.rag_backend">
                                                <option value="hybrid">混合（向量 + 关键词）</option>
                                                <option value="vector">仅向量</option>
                                                <option value="keyword">仅关键词</option>
                                            </select>
                                        </div>
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-vector-distance">向量阈值</label>
                                            <input class="form-control" id="ai-vector-distance" type="number" step="0.01" min="0" max="2"
                                                   v-model="settingsForm.retrieval_max_distance">
                                        </div>
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-keyword-distance">关键词阈值</label>
                                            <input class="form-control" id="ai-keyword-distance" type="number" step="0.01" min="0" max="1"
                                                   v-model="settingsForm.keyword_max_distance">
                                        </div>
                                    </div>
                                    <div class="row g-3">
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-max-history">保留最近消息</label>
                                            <input class="form-control" id="ai-max-history" type="number" min="2" max="50"
                                                   v-model.number="settingsForm.max_history">
                                            <p class="form-text mb-0">每次带给模型的消息条数。</p>
                                        </div>
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-summary-trigger">压缩触发条数</label>
                                            <input class="form-control" id="ai-summary-trigger" type="number" min="4" max="200"
                                                   v-model.number="settingsForm.summary_trigger">
                                            <p class="form-text mb-0">总消息超过此数才把旧消息压成摘要。</p>
                                        </div>
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-reasoning">思考模式</label>
                                            <select class="form-select" id="ai-reasoning" v-model="settingsForm.reasoning_effort">
                                                <option value="">不传（跟随模型默认）</option>
                                                <option value="low">low</option>
                                                <option value="medium">medium</option>
                                                <option value="high">high</option>
                                            </select>
                                            <p class="form-text mb-0">模型不支持时选「不传」。</p>
                                        </div>
                                    </div>
                                    <div class="row g-3">
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-daily-questions">每日提问上限</label>
                                            <input class="form-control" id="ai-daily-questions" type="number" min="0" max="100000"
                                                   v-model.number="settingsForm.daily_questions">
                                            <p class="form-text mb-0">每个账号每天最多问几次，0 表示不限。</p>
                                        </div>
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-min-interval">提问最小间隔（秒）</label>
                                            <input class="form-control" id="ai-min-interval" type="number" min="0" max="3600"
                                                   v-model.number="settingsForm.min_interval_seconds">
                                            <p class="form-text mb-0">两次提问之间至少隔几秒，0 表示不限。</p>
                                        </div>
                                        <div class="col-12 col-md-4">
                                            <label class="form-label" for="ai-request-timeout">请求超时（秒）</label>
                                            <input class="form-control" id="ai-request-timeout" type="number" min="5" max="600"
                                                   v-model.number="settingsForm.request_timeout">
                                            <p class="form-text mb-0">单次模型请求多久算失败，慢模型要调大。</p>
                                        </div>
                                    </div>
                                </section>
                            </div>
                        </form>
                    </div>
                    <div class="modal-footer modal-footer--sticky">
                        <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">关闭</button>
                        <button type="submit" class="btn btn-primary" form="ai-settings-form" :disabled="settingsSaving || settingsLoading">
                            [[ settingsSaving ? '保存中…' : '保存' ]]
                        </button>
                    </div>
                </div>
            </div>
        </div>

        <div v-if="is_admin" class="modal fade" id="aiKnowledgeModal" ref="knowledgeModal" tabindex="-1"
             aria-labelledby="aiKnowledgeModalLabel" aria-hidden="true">
            <div class="modal-dialog modal-dialog-centered modal-xl modal-dialog-scrollable modal-shell">
                <div class="modal-content modal-surface">
                    <div class="modal-header">
                        <h2 class="modal-title fs-5" id="aiKnowledgeModalLabel">添加知识库条目</h2>
                        <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="关闭"></button>
                    </div>
                    <div class="modal-body modal-body--scroll">
                        <p v-if="knowledgeError" class="alert alert-danger" role="alert">[[ knowledgeError ]]</p>
                    <section class="config-section-card mb-3" aria-label="知识库现状">
                            <div class="config-section-heading">
                                <span class="config-section-index">00</span>
                                <div><h3>知识库现状</h3><p>新增条目先落库，向量要跑 build_knowledge 才建。</p></div>
                            </div>
                            <p class="mb-0" role="status">
                                共 <strong>[[ knowledge.total ]]</strong> 条，已建向量 <strong>[[ knowledge.embedded ]]</strong> 条。
                                <button type="button" class="btn btn-outline-secondary btn-sm ms-2" :disabled="knowledgeLoading" @click="loadKnowledge">
                                    [[ knowledgeLoading ? '读取中…' : '刷新' ]]
                                </button>
                            </p>
                        </section>
                        <section class="config-section-card mb-3" aria-label="单条添加">
                            <div class="config-section-heading">
                                <span class="config-section-index">01</span>
                                <div><h3>单条添加</h3><p>一条手册片段或处置经验，标题写清设备与场景。</p></div>
                            </div>
                            <p v-if="addError" class="alert alert-danger" role="alert">[[ addError ]]</p>
                            <p v-if="addMessage" class="alert alert-success" role="status">[[ addMessage ]]</p>
                            <form @submit.prevent="addKnowledge">
                                <div class="row g-3">
                                    <div class="col-12 col-md-8">
                                        <label class="form-label" for="ai-knowledge-title">标题</label>
                                        <input class="form-control" id="ai-knowledge-title" type="text" v-model="knowledgeForm.title" autocomplete="off">
                                    </div>
                                    <div class="col-12 col-md-4">
                                        <label class="form-label" for="ai-knowledge-category">分类</label>
                                        <select class="form-select" id="ai-knowledge-category" v-model="knowledgeForm.category">
                                <option value="">未分类</option>
                                <option v-for="item in categories" :key="item" :value="item">[[ item ]]</option>
                            </select>
                                    </div>
                                    <div class="col-12">
                                        <label class="form-label" for="ai-knowledge-content">内容</label>
                                        <textarea class="form-control" id="ai-knowledge-content" rows="4" v-model="knowledgeForm.content"></textarea>
                                    </div>
                                </div>
                                <button type="submit" class="btn btn-primary mt-3" :disabled="adding">[[ adding ? '保存中…' : '保存这一条' ]]</button>
                            </form>
                        </section>
                        <section class="config-section-card mb-3" aria-label="表格导入">
                            <div class="config-section-heading">
                                <span class="config-section-index">02</span>
                                <div><h3>表格导入</h3><p>从 Excel 直接粘贴或粘 CSV；列顺序：标题、内容、分类。</p></div>
                            </div>
                            <p v-if="importError" class="alert alert-danger" role="alert">[[ importError ]]</p>
                            <p v-if="importMessage" class="alert alert-success" role="status">[[ importMessage ]]</p>
                            <ul v-if="importSkipped.length" class="ai-chat__skipped" aria-label="跳过明细">
                                <li v-for="(item, index) in importSkipped" :key="index">第 [[ item.line ]] 行：[[ item.reason ]]</li>
                            </ul>
                            <div class="mb-2">
                            <label class="form-label" for="ai-import-file">选择文件</label>
                            <input class="form-control" type="file" id="ai-import-file"
                                   accept=".csv,.txt,.tsv,text/csv,text/plain"
                                   @change="onFilePicked">
                        </div>
                        <p class="text-body-secondary small mb-2">
                            支持 CSV / TXT / TSV，三列依次是标题、内容、分类，首行可以是表头。
                            Excel 请先「另存为 CSV（逗号分隔）」——.xlsx 是二进制格式，读不了。
                        </p>
                        <p v-if="importName" class="small mb-2">
                            已选：[[ importName ]]
                            <button class="btn btn-sm btn-link p-0 ms-2 align-baseline"
                                    type="button" @click="clearFile">清除</button>
                        </p>
                        <p v-if="importError" class="text-danger small mb-2">[[ importError ]]</p>
                        <p v-if="importMessage" class="text-success small mb-2">[[ importMessage ]]</p>
                        <ul v-if="importSkipped.length" class="small text-body-secondary mb-2">
                            <li v-for="item in importSkipped" :key="item.line">
                                第 [[ item.line ]] 行：[[ item.reason ]]
                            </li>
                        </ul>
                            <p class="form-text">支持逗号或制表符分隔；首行是表头会自动跳过；字段里的逗号用引号包起来。</p>
                            <button type="button" class="btn btn-primary mt-2" :disabled="importing" @click="runImport">
                                [[ importing ? '导入中…' : '导入' ]]
                            </button>
                        </section>
                        <section class="config-section-card mb-0" aria-label="测试检索">
                            <div class="config-section-heading">
                                <span class="config-section-index">03</span>
                                <div><h3>测试检索</h3><p>直接跑一遍 retrieve()，看每条为什么进、为什么没进。调阈值别靠猜。</p></div>
                            </div>
                            <div class="d-flex gap-2 mb-2">
                                <input class="form-control" type="text" v-model="probeQuery"
                                       placeholder="输入一句运维问题，例如：S5735 端口不通"
                                       @keydown.enter.prevent="runProbe">
                                <button class="btn btn-outline-primary text-nowrap" type="button"
                                        :disabled="probing || !probeQuery.trim()" @click="runProbe">
                                    [[ probing ? '检索中…' : '试一下' ]]
                                </button>
                            </div>
                            <p v-if="probeError" class="text-danger small mb-2">[[ probeError ]]</p>
                            <p v-if="probeDone" class="small mb-2">
                                命中 [[ probeHits.length ]] 条
                                <span v-if="!probeHits.length">—— 说明这条问题在知识库里找不到依据，会被拒答。</span>
                            </p>
                            <table v-if="probeHits.length" class="table table-sm small mb-0">
                                <thead><tr><th>标题</th><th>分类</th><th>距离</th><th>得分</th><th>来源</th></tr></thead>
                                <tbody>
                                    <tr v-for="hit in probeHits" :key="hit.title">
                                        <td>[[ hit.title ]]</td>
                                        <td>[[ hit.category ]]</td>
                                        <td>[[ hit.distance ]]</td>
                                        <td>[[ hit.score === null ? '—' : hit.score ]]</td>
                                        <td>[[ hit.via ]]</td>
                                    </tr>
                                </tbody>
                            </table>
                        </section>
                    </div>
                    <div class="modal-footer modal-footer--sticky">
                        <button type="button" class="btn btn-outline-secondary" data-bs-dismiss="modal">关闭</button>
                    </div>
                </div>
            </div>
        </div>
    </div>
`,
};
