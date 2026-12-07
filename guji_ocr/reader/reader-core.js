/* Reader state, configuration, lifecycle and native bridges. Classic global script; load after reader-ocr.js and reader-tools.js. */
/* Load optional export libraries only when a feature actually needs them. */
(function () {
    const definitions = {
        JSZip: ['https://cdnjs.cloudflare.com/ajax/libs/jszip/3.10.1/jszip.min.js', '../assets/libs/jszip.min.js'],
        PDFLib: ['https://cdnjs.cloudflare.com/ajax/libs/pdf-lib/1.17.1/pdf-lib.min.js', '../assets/libs/pdf-lib.min.js'],
        opentype: ['https://cdnjs.cloudflare.com/ajax/libs/opentype.js/1.3.4/opentype.min.js', '../assets/libs/opentype.min.js'],
        html2pdf: ['https://cdnjs.cloudflare.com/ajax/libs/html2pdf.js/0.10.1/html2pdf.bundle.min.js', '../assets/libs/html2pdf.bundle.min.js'],
        html2canvas: ['https://cdnjs.cloudflare.com/ajax/libs/html2canvas/1.4.1/html2canvas.min.js', '../assets/libs/html2canvas.min.js']
    };
    const pending = Object.create(null);
    window.ensureReaderLibrary = function (name) {
        if (window[name]) return Promise.resolve(window[name]);
        if (pending[name]) return pending[name];
        if (!definitions[name]) return Promise.reject(new Error('未知组件：' + name));
        pending[name] = (async function () {
            for (const url of definitions[name]) {
                try {
                    await new Promise(function (resolve, reject) {
                        const script = document.createElement('script');
                        let settled = false;
                        const timer = setTimeout(function () { finish(new Error('组件加载超时：' + name)); }, 12000);
                        function finish(error) {
                            if (settled) return;
                            settled = true;
                            clearTimeout(timer);
                            script.onload = script.onerror = null;
                            if (error) { script.remove(); reject(error); } else resolve();
                        }
                        script.src = url;
                        script.onload = function () { finish(window[name] ? null : new Error('组件未初始化：' + name)); };
                        script.onerror = function () { finish(new Error('组件加载失败：' + name)); };
                        document.head.appendChild(script);
                    });
                    return window[name];
                } catch (error) {
                    if (window[name]) return window[name];
                }
            }
            throw new Error(name + ' 组件无法加载，请检查网络后重试');
        })().catch(function (error) { delete pending[name]; throw error; });
        return pending[name];
    };
})();

;

        // ==================== 通用历史记录管理类 ====================
        class HistoryManager {
            constructor(maxSize = 50) {
                this.history = [];
                this.currentIndex = -1;
                this.maxSize = maxSize;
                this.isUndoing = false;
            }

            push(state) {
                if (this.isUndoing) return;

                // 如果内容没有变化，不保存
                if (this.currentIndex >= 0 && this.history[this.currentIndex] === state) {
                    return;
                }

                // 删除当前位置之后的历史记录
                this.history = this.history.slice(0, this.currentIndex + 1);

                // 添加新记录
                this.history.push(state);

                // 限制历史记录大小
                if (this.history.length > this.maxSize) {
                    this.history.shift();
                } else {
                    this.currentIndex++;
                }
            }

            undo(getStateFn, setStateFn, onSuccess, onEmpty) {
                if (this.currentIndex <= 0) {
                    if (onEmpty) onEmpty();
                    return false;
                }

                this.isUndoing = true;
                this.currentIndex--;
                setStateFn(this.history[this.currentIndex]);
                if (onSuccess) onSuccess();

                setTimeout(() => {
                    this.isUndoing = false;
                }, 100);
                return true;
            }

            redo(setStateFn, onSuccess, onEmpty) {
                if (this.currentIndex >= this.history.length - 1) {
                    if (onEmpty) onEmpty();
                    return false;
                }

                this.isUndoing = true;
                this.currentIndex++;
                setStateFn(this.history[this.currentIndex]);
                if (onSuccess) onSuccess();

                setTimeout(() => {
                    this.isUndoing = false;
                }, 100);
                return true;
            }

            canUndo() {
                return this.currentIndex > 0;
            }

            canRedo() {
                return this.currentIndex < this.history.length - 1;
            }

            clear() {
                this.history = [];
                this.currentIndex = -1;
            }
        }
;

        // ==================== 历史记录管理类结束 ====================

        // 先定义函数，再在load事件中调用
        // 撤销/恢复历史记录管理
        const inputTextHistory = new HistoryManager(50);
;


        // ==================== 通用 UI 工具类 ====================
        // Modal 管理工具
        const Modal = {
            show(id) {
                const modal = document.getElementById(id);
                if (modal) {
                    modal.style.display = 'flex';
                    modal.classList.add('active');
                }
            },
            hide(id) {
                const modal = document.getElementById(id);
                if (modal) {
                    modal.style.display = 'none';
                    modal.classList.remove('active');
                }
            },
            toggle(id) {
                const modal = document.getElementById(id);
                if (modal) {
                    const isHidden = modal.style.display === 'none' || !modal.classList.contains('active');
                    if (isHidden) {
                        this.show(id);
                    } else {
                        this.hide(id);
                    }
                }
            }
        };
;


        // Dropdown 下拉菜单管理类
        class Dropdown {
            constructor(triggerId, menuId, options = {}) {
                this.trigger = document.getElementById(triggerId);
                this.menu = document.getElementById(menuId);
                this.options = {
                    closeOnClickOutside: true,
                    ...options
                };
                this.isOpen = false;
                this.init();
            }

            init() {
                if (!this.trigger || !this.menu) return;

                // 触发按钮点击
                this.trigger.addEventListener('click', (e) => {
                    e.stopPropagation();
                    this.toggle();
                });

                // 点击外部关闭
                if (this.options.closeOnClickOutside) {
                    document.addEventListener('click', (e) => {
                        if (this.isOpen && !this.menu.contains(e.target) && !this.trigger.contains(e.target)) {
                            this.hide();
                        }
                    });
                }
            }

            toggle() {
                if (this.isOpen) {
                    this.hide();
                } else {
                    this.show();
                }
            }

            show() {
                if (!this.menu) return;
                this.menu.classList.remove('hidden');
                this.menu.style.display = 'block';
                this.isOpen = true;
            }

            hide() {
                if (!this.menu) return;
                this.menu.classList.add('hidden');
                this.menu.style.display = 'none';
                this.isOpen = false;
            }
        }
;


        // 元素缓存工具
        const ElementCache = {
            cache: {},
            get(id) {
                if (!this.cache[id]) {
                    this.cache[id] = document.getElementById(id);
                }
                return this.cache[id];
            },
            clear() {
                this.cache = {};
            }
        };
;


        // ==================== Storage 存储工具类 ====================
        const Storage = {
            // 配置始终保存在本机统一命名空间；账号只用于未来的云端同步。
            _getKey(key) {
                return key;
            },

            // 获取字符串值
            get(key, defaultValue = null) {
                try {
                    const value = localStorage.getItem(this._getKey(key));
                    return value !== null ? value : defaultValue;
                } catch (e) {
                    console.error('Storage get error:', e);
                    return defaultValue;
                }
            },

            // 设置字符串值
            set(key, value) {
                try {
                    localStorage.setItem(this._getKey(key), value);
                    return true;
                } catch (e) {
                    console.error('Storage set error:', e);
                    return false;
                }
            },

            // 删除值
            remove(key) {
                try {
                    localStorage.removeItem(this._getKey(key));
                    return true;
                } catch (e) {
                    console.error('Storage remove error:', e);
                    return false;
                }
            },

            // 获取 JSON 对象
            getJSON(key, defaultValue = null) {
                try {
                    const value = this.get(key);
                    return value ? JSON.parse(value) : defaultValue;
                } catch (e) {
                    console.error('Storage getJSON error:', e);
                    return defaultValue;
                }
            },

            // 设置 JSON 对象
            setJSON(key, value) {
                try {
                    this.set(key, JSON.stringify(value));
                    return true;
                } catch (e) {
                    console.error('Storage setJSON error:', e);
                    return false;
                }
            }
        };
;

        // ==================== Storage 工具类结束 ====================

        // ==================== 常量定义 ====================
        const MESSAGES = {
            // 撤销/恢复
            NO_UNDO: '没有可撤销的操作',
            NO_REDO: '没有可恢复的操作',
            UNDONE: '已撤销',
            REDONE: '已恢复',

            // 分页导航
            FIRST_PAGE: '已经是第一页',
            LAST_PAGE: '已经是最后一页',

            // 内容相关
            NO_CONTENT: '没有内容可传输',
            NO_MARKS: '没有标记的内容',

            // 操作成功
            SAVED: '已保存',
            COPIED: '已复制到剪贴板',
            DELETED: '已删除',

            // 操作失败
            SAVE_FAILED: '保存失败',
            COPY_FAILED: '复制失败',
            LOAD_FAILED: '加载失败',

            // 提示信息
            PLEASE_LOGIN: '请先登录',
            SELECT_FILE: '请选择文件',
            PROCESSING: '处理中...'
        };
;

        // ==================== 安全工具函数结束 ====================

        // ==================== 加密存储工具 ====================
        /**
         * 安全的本地存储管理器
         * 对敏感数据进行简单加密存储
         */
        const SecureStorage = {
            // 简单的异或加密密钥（实际应用中应使用更安全的密钥管理）
            _key: 'tianzhen_secure_key_2024',
            
            /**
             * 简单的字符串加密（XOR + Base64）
             * @param {string} text - 明文
             * @returns {string} 密文
             */
            _encrypt(text) {
                if (!text) return '';
                try {
                    let result = '';
                    for (let i = 0; i < text.length; i++) {
                        const charCode = text.charCodeAt(i) ^ this._key.charCodeAt(i % this._key.length);
                        result += String.fromCharCode(charCode);
                    }
                    return btoa(result);
                } catch (e) {
                    console.error('Encryption error:', e);
                    return '';
                }
            },
            
            /**
             * 解密字符串
             * @param {string} encrypted - 密文
             * @returns {string} 明文
             */
            _decrypt(encrypted) {
                if (!encrypted) return '';
                try {
                    const text = atob(encrypted);
                    let result = '';
                    for (let i = 0; i < text.length; i++) {
                        const charCode = text.charCodeAt(i) ^ this._key.charCodeAt(i % this._key.length);
                        result += String.fromCharCode(charCode);
                    }
                    return result;
                } catch (e) {
                    console.error('Decryption error:', e);
                    return '';
                }
            },
            
            /**
             * 安全存储字符串
             * @param {string} key - 键名
             * @param {string} value - 值
             */
            set(key, value) {
                try {
                    const encrypted = this._encrypt(value);
                    localStorage.setItem(key, encrypted);
                    return true;
                } catch (e) {
                    console.error('SecureStorage set error:', e);
                    return false;
                }
            },
            
            /**
             * 安全获取字符串
             * @param {string} key - 键名
             * @param {string} defaultValue - 默认值
             * @returns {string} 值
             */
            get(key, defaultValue = '') {
                try {
                    const encrypted = localStorage.getItem(key);
                    if (!encrypted) return defaultValue;
                    return this._decrypt(encrypted);
                } catch (e) {
                    console.error('SecureStorage get error:', e);
                    return defaultValue;
                }
            },
            
            /**
             * 安全存储对象
             * @param {string} key - 键名
             * @param {Object} value - 对象
             */
            setJSON(key, value) {
                try {
                    const json = JSON.stringify(value);
                    return this.set(key, json);
                } catch (e) {
                    console.error('SecureStorage setJSON error:', e);
                    return false;
                }
            },
            
            /**
             * 安全获取对象
             * @param {string} key - 键名
             * @param {Object} defaultValue - 默认值
             * @returns {Object} 对象
             */
            getJSON(key, defaultValue = null) {
                try {
                    const json = this.get(key);
                    if (!json) return defaultValue;
                    return JSON.parse(json);
                } catch (e) {
                    console.error('SecureStorage getJSON error:', e);
                    return defaultValue;
                }
            },
            
            /**
             * 删除存储项
             * @param {string} key - 键名
             */
            remove(key) {
                try {
                    localStorage.removeItem(key);
                    return true;
                } catch (e) {
                    console.error('SecureStorage remove error:', e);
                    return false;
                }
            },
            
            /**
             * 安全存储敏感配置（如API Key）
             * 自动添加前缀并加密
             * @param {string} configKey - 配置键名
             * @param {string} value - 配置值
             */
            setSecureConfig(configKey, value) {
                const secureKey = `secure_config_${configKey}`;
                return this.set(secureKey, value);
            },
            
            /**
             * 获取敏感配置
             * @param {string} configKey - 配置键名
             * @param {string} defaultValue - 默认值
             * @returns {string} 配置值
             */
            getSecureConfig(configKey, defaultValue = '') {
                const secureKey = `secure_config_${configKey}`;
                return this.get(secureKey, defaultValue);
            }
        };
;

        // ==================== 加密存储工具结束 ====================

        // ==================== 性能优化工具 ====================
        /**
         * DOM 操作优化工具
         */
        const DOMUtils = {
            /**
             * 使用 DocumentFragment 批量插入元素
             * @param {HTMLElement} container - 容器元素
             * @param {Array<HTMLElement>} elements - 元素数组
             */
            appendBatch(container, elements) {
                if (!container || !elements || elements.length === 0) return;
                const fragment = document.createDocumentFragment();
                elements.forEach(el => fragment.appendChild(el));
                container.appendChild(fragment);
            },

            /**
             * 清空元素内容（高效方式）
             * @param {HTMLElement} element - 目标元素
             */
            clear(element) {
                if (!element) return;
                // 使用 textContent 比 innerHTML = '' 更快
                element.textContent = '';
            },

            /**
             * 创建元素并设置属性（批量操作）
             * @param {string} tag - 标签名
             * @param {Object} attrs - 属性对象
             * @param {string|HTMLElement} content - 内容
             * @returns {HTMLElement} 创建的元素
             */
            createElement(tag, attrs = {}, content = '') {
                const el = document.createElement(tag);
                Object.entries(attrs).forEach(([key, value]) => {
                    if (key === 'className') {
                        el.className = value;
                    } else if (key === 'dataset') {
                        Object.entries(value).forEach(([k, v]) => {
                            el.dataset[k] = v;
                        });
                    } else {
                        el.setAttribute(key, value);
                    }
                });
                if (content) {
                    if (typeof content === 'string') {
                        el.textContent = content;
                    } else {
                        el.appendChild(content);
                    }
                }
                return el;
            },

            /**
             * 延迟加载图片
             * @param {string} selector - 图片选择器
             */
            lazyLoadImages(selector = 'img[data-src]') {
                const images = document.querySelectorAll(selector);
                const imageObserver = new IntersectionObserver((entries, observer) => {
                    entries.forEach(entry => {
                        if (entry.isIntersecting) {
                            const img = entry.target;
                            img.src = img.dataset.src;
                            img.removeAttribute('data-src');
                            observer.unobserve(img);
                        }
                    });
                });
                images.forEach(img => imageObserver.observe(img));
            }
        };
;


        /**
         * 异步队列 - 控制并发数
         * @param {number} concurrency - 并发数
         */
        class AsyncQueue {
            constructor(concurrency = 3) {
                this.concurrency = concurrency;
                this.running = 0;
                this.queue = [];
            }

            async add(task) {
                return new Promise((resolve, reject) => {
                    this.queue.push({ task, resolve, reject });
                    this.run();
                });
            }

            async run() {
                if (this.running >= this.concurrency || this.queue.length === 0) return;

                this.running++;
                const { task, resolve, reject } = this.queue.shift();

                try {
                    const result = await task();
                    resolve(result);
                } catch (error) {
                    reject(error);
                } finally {
                    this.running--;
                    this.run();
                }
            }
        }
;

        // ==================== 性能优化工具结束 ====================

        // ==================== UI 工具类结束 ====================

        // ==================== 输入验证工具 ====================
        /**
         * 输入验证工具
         */
        const Validator = {
            /**
             * 验证文本长度
             * @param {string} text - 文本
             * @param {Object} options - 选项
             * @returns {Object} 验证结果
             */
            textLength(text, options = {}) {
                const { min = 0, max = Infinity, required = false } = options;
                const length = text ? text.length : 0;

                if (required && length === 0) {
                    return { valid: false, error: '此项为必填项' };
                }
                if (length < min) {
                    return { valid: false, error: `最少需要 ${min} 个字符` };
                }
                if (length > max) {
                    return { valid: false, error: `最多允许 ${max} 个字符` };
                }
                return { valid: true };
            },

            /**
             * 验证邮箱格式
             * @param {string} email - 邮箱
             * @returns {Object} 验证结果
             */
            email(email) {
                const pattern = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
                if (!email) {
                    return { valid: false, error: '邮箱不能为空' };
                }
                if (!pattern.test(email)) {
                    return { valid: false, error: '邮箱格式不正确' };
                }
                return { valid: true };
            },

            /**
             * 验证URL格式
             * @param {string} url - URL
             * @returns {Object} 验证结果
             */
            url(url) {
                try {
                    new URL(url);
                    return { valid: true };
                } catch {
                    return { valid: false, error: 'URL格式不正确' };
                }
            },

            /**
             * 验证API Key格式
             * @param {string} apiKey - API Key
             * @returns {Object} 验证结果
             */
            apiKey(apiKey) {
                if (!apiKey || apiKey.trim().length === 0) {
                    return { valid: false, error: 'API Key不能为空' };
                }
                if (apiKey.length < 10) {
                    return { valid: false, error: 'API Key格式不正确（过短）' };
                }
                return { valid: true };
            },

            /**
             * 验证文件内容（防止恶意内容）
             * @param {string} content - 文件内容
             * @returns {Object} 验证结果
             */
            fileContent(content) {
                if (!content) {
                    return { valid: false, error: '文件内容为空' };
                }

                // 检查是否包含可疑的脚本标签
                const suspiciousPatterns = [
                    /\x3Cscript\b[^<]*(?:(?!<\x2fscript>)<[^<]*)*<\x2fscript>/gi,
                    /javascript:/gi,
                    /on\w+\s*=/gi,
                    /<iframe/gi,
                    /<object/gi,
                    /<embed/gi
                ];

                for (const pattern of suspiciousPatterns) {
                    if (pattern.test(content)) {
                        return { valid: false, error: '文件内容包含可疑代码，可能存在安全风险' };
                    }
                }

                // 检查文件大小（字符数）
                const maxChars = 50 * 1024 * 1024; // 50MB字符数
                if (content.length > maxChars) {
                    return { valid: false, error: '文件内容过大' };
                }

                return { valid: true };
            },

            /**
             * 验证文件名
             * @param {string} filename - 文件名
             * @returns {Object} 验证结果
             */
            filename(filename) {
                if (!filename) {
                    return { valid: false, error: '文件名不能为空' };
                }

                // 检查非法字符
                const invalidChars = /[<>:"|?*]/;
                if (invalidChars.test(filename)) {
                    return { valid: false, error: '文件名包含非法字符' };
                }

                // 检查长度
                if (filename.length > 255) {
                    return { valid: false, error: '文件名过长' };
                }

                return { valid: true };
            },

            /**
             * 验证数字范围
             * @param {number} value - 数值
             * @param {Object} options - 选项
             * @returns {Object} 验证结果
             */
            numberRange(value, options = {}) {
                const { min = -Infinity, max = Infinity, integer = false } = options;
                const num = Number(value);

                if (isNaN(num)) {
                    return { valid: false, error: '请输入有效的数字' };
                }

                if (integer && !Number.isInteger(num)) {
                    return { valid: false, error: '请输入整数' };
                }

                if (num < min) {
                    return { valid: false, error: `数值不能小于 ${min}` };
                }

                if (num > max) {
                    return { valid: false, error: `数值不能大于 ${max}` };
                }

                return { valid: true };
            },

            /**
             * 验证JSON格式
             * @param {string} jsonString - JSON字符串
             * @returns {Object} 验证结果
             */
            json(jsonString) {
                try {
                    JSON.parse(jsonString);
                    return { valid: true };
                } catch (e) {
                    return { valid: false, error: 'JSON格式不正确: ' + e.message };
                }
            },

            /**
             * 验证正则表达式
             * @param {string} pattern - 正则表达式
             * @returns {Object} 验证结果
             */
            regex(pattern) {
                try {
                    new RegExp(pattern);
                    return { valid: true };
                } catch (e) {
                    return { valid: false, error: '正则表达式格式不正确' };
                }
            },

            /**
             * 验证中文文本
             * @param {string} text - 文本
             * @param {Object} options - 选项
             * @returns {Object} 验证结果
             */
            chineseText(text, options = {}) {
                const { allowPunctuation = true, minLength = 0 } = options;

                if (!text || text.length < minLength) {
                    return { valid: false, error: `文本长度不能少于 ${minLength} 个字符` };
                }

                // 检查是否包含中文字符
                const chinesePattern = /[\u4e00-\u9fa5]/;
                if (!chinesePattern.test(text)) {
                    return { valid: false, error: '文本应包含中文字符' };
                }

                return { valid: true };
            }
        };
;


        /**
         * 表单验证器
         */
        class FormValidator {
            constructor(formId) {
                this.form = document.getElementById(formId);
                this.errors = {};
                this.rules = {};
            }

            /**
             * 添加验证规则
             * @param {string} fieldName - 字段名
             * @param {Function} validator - 验证函数
             * @param {string} errorMessage - 错误消息
             */
            addRule(fieldName, validator, errorMessage) {
                if (!this.rules[fieldName]) {
                    this.rules[fieldName] = [];
                }
                this.rules[fieldName].push({ validator, errorMessage });
            }

            /**
             * 验证单个字段
             * @param {string} fieldName - 字段名
             * @returns {boolean} 是否有效
             */
            validateField(fieldName) {
                const field = this.form.querySelector(`[name="${fieldName}"]`);
                if (!field) return true;

                const value = field.value;
                const rules = this.rules[fieldName] || [];

                for (const rule of rules) {
                    const result = rule.validator(value);
                    if (!result.valid) {
                        this.errors[fieldName] = result.error || rule.errorMessage;
                        return false;
                    }
                }

                delete this.errors[fieldName];
                return true;
            }

            /**
             * 验证整个表单
             * @returns {boolean} 是否全部有效
             */
            validate() {
                let isValid = true;
                for (const fieldName of Object.keys(this.rules)) {
                    if (!this.validateField(fieldName)) {
                        isValid = false;
                    }
                }
                return isValid;
            }

            /**
             * 获取错误信息
             * @returns {Object} 错误对象
             */
            getErrors() {
                return this.errors;
            }

            /**
             * 显示错误信息
             * @param {string} fieldName - 字段名
             */
            showError(fieldName) {
                const error = this.errors[fieldName];
                if (!error) return;

                const field = this.form.querySelector(`[name="${fieldName}"]`);
                if (field) {
                    // 添加错误样式
                    field.classList.add('border-red-500');

                    // 显示错误消息
                    let errorEl = field.parentElement.querySelector('.error-message');
                    if (!errorEl) {
                        errorEl = document.createElement('span');
                        errorEl.className = 'error-message text-red-500 text-xs mt-1';
                        field.parentElement.appendChild(errorEl);
                    }
                    errorEl.textContent = error;
                }
            }

            /**
             * 清除错误信息
             * @param {string} fieldName - 字段名
             */
            clearError(fieldName) {
                const field = this.form.querySelector(`[name="${fieldName}"]`);
                if (field) {
                    field.classList.remove('border-red-500');
                    const errorEl = field.parentElement.querySelector('.error-message');
                    if (errorEl) {
                        errorEl.remove();
                    }
                }
                delete this.errors[fieldName];
            }
        }
;

        // ==================== 输入验证工具结束 ====================

        // ==================== 模块化架构核心 ====================
        /**
         * 米壳应用核心命名空间
         * 所有模块都挂载在此命名空间下
         */
        const TianZhen = {
            // 版本信息
            version: '44.0.0',
            
            // 配置
            config: {
                maxHistorySize: 50,
                autoSaveInterval: 30000, // 30秒
                maxFileSize: 10 * 1024 * 1024, // 10MB
                supportedFormats: ['.txt', '.md', '.json', '.docx', '.pdf']
            },
            
            // 状态（只读，通过setState修改）
            _state: {
                currentUser: null,
                isProcessing: false,
                currentModule: 'textCheck', // textCheck, collation, ocr, literature, aiBatch
                isInputTextFilterMode: false,
                inputTextOriginalHTML: '',
                unsavedChanges: false
            },
            
            // 获取状态
            getState(key) {
                if (key) {
                    return this._state[key];
                }
                return { ...this._state };
            },
            
            // 设置状态（触发事件）
            setState(key, value) {
                const oldValue = this._state[key];
                this._state[key] = value;
                
                // 触发状态变更事件
                EventBus.emit('state:changed', { key, value, oldValue });
                EventBus.emit(`state:${key}:changed`, { value, oldValue });
                
                return this;
            },
            
            // 初始化
            init() {
                console.log(`米壳繁简字检查助手 V${this.version} 初始化中...`);
                
                // 初始化各模块
                Object.values(this.modules).forEach(module => {
                    if (module.init && typeof module.init === 'function') {
                        module.init();
                    }
                });
                
                // 设置自动保存
                this._setupAutoSave();
                
                console.log('初始化完成');
                EventBus.emit('app:initialized');
            },
            
            // 自动保存
            _setupAutoSave() {
                setInterval(() => {
                    if (this._state.unsavedChanges) {
                        this.modules.textCheck.autoSave();
                    }
                }, this.config.autoSaveInterval);
            },
            
            // 模块命名空间
            modules: {}
        };
;


        /**
         * 事件总线 - 实现模块间通信
         */
        const EventBus = {
            _events: {},
            
            // 订阅事件
            on(event, callback, once = false) {
                if (!this._events[event]) {
                    this._events[event] = [];
                }
                this._events[event].push({ callback, once });
                return () => this.off(event, callback); // 返回取消订阅函数
            },
            
            // 订阅一次
            once(event, callback) {
                return this.on(event, callback, true);
            },
            
            // 取消订阅
            off(event, callback) {
                if (!this._events[event]) return;
                this._events[event] = this._events[event].filter(
                    item => item.callback !== callback
                );
            },
            
            // 触发事件
            emit(event, data) {
                if (!this._events[event]) return;
                
                this._events[event].forEach(item => {
                    try {
                        item.callback(data);
                    } catch (error) {
                        console.error(`事件处理错误 [${event}]:`, error);
                    }
                    
                    // 一次性事件，触发后移除
                    if (item.once) {
                        this.off(event, item.callback);
                    }
                });
            },
            
            // 清除所有事件
            clear() {
                this._events = {};
            }
        };
;


        /**
         * 组件基类 - 所有UI组件的基类
         */
        class Component {
            constructor(options = {}) {
                this.id = options.id || `component_${Date.now()}`;
                this.element = null;
                this.children = [];
                this.listeners = [];
                this.state = { ...options.initialState };
                this.props = { ...options.props };
                
                // 自动绑定方法
                this.render = this.render.bind(this);
                this.update = this.update.bind(this);
            }
            
            // 创建DOM元素
            createElement(tag = 'div', attributes = {}, children = []) {
                const el = document.createElement(tag);
                
                Object.entries(attributes).forEach(([key, value]) => {
                    if (key === 'className') {
                        el.className = value;
                    } else if (key === 'dataset') {
                        Object.entries(value).forEach(([k, v]) => {
                            el.dataset[k] = v;
                        });
                    } else if (key.startsWith('on') && typeof value === 'function') {
                        const event = key.slice(2).toLowerCase();
                        el.addEventListener(event, value);
                        this.listeners.push({ el, event, handler: value });
                    } else {
                        el.setAttribute(key, value);
                    }
                });
                
                children.forEach(child => {
                    if (typeof child === 'string') {
                        el.appendChild(document.createTextNode(child));
                    } else if (child instanceof Component) {
                        this.children.push(child);
                        el.appendChild(child.render());
                    } else if (child instanceof HTMLElement) {
                        el.appendChild(child);
                    }
                });
                
                return el;
            }
            
            // 设置状态
            setState(newState) {
                const prevState = { ...this.state };
                this.state = { ...this.state, ...newState };
                
                if (this.shouldUpdate(prevState, this.state)) {
                    this.update();
                }
                
                if (this.onStateChange) {
                    this.onStateChange(this.state, prevState);
                }
            }
            
            // 判断是否需要更新
            shouldUpdate(prevState, newState) {
                return JSON.stringify(prevState) !== JSON.stringify(newState);
            }
            
            // 渲染组件（子类必须实现）
            render() {
                throw new Error('Component must implement render() method');
            }
            
            // 更新组件
            update() {
                const newElement = this.render();
                if (this.element && this.element.parentNode) {
                    this.element.parentNode.replaceChild(newElement, this.element);
                }
                this.element = newElement;
            }
            
            // 挂载到DOM
            mount(container) {
                if (typeof container === 'string') {
                    container = document.getElementById(container);
                }
                if (container) {
                    this.element = this.render();
                    container.appendChild(this.element);
                }
                return this;
            }
            
            // 卸载组件
            unmount() {
                // 移除事件监听
                this.listeners.forEach(({ el, event, handler }) => {
                    el.removeEventListener(event, handler);
                });
                this.listeners = [];
                
                // 卸载子组件
                this.children.forEach(child => child.unmount());
                this.children = [];
                
                // 移除DOM元素
                if (this.element && this.element.parentNode) {
                    this.element.parentNode.removeChild(this.element);
                }
                this.element = null;
            }
            
            // 查找子元素
            querySelector(selector) {
                return this.element ? this.element.querySelector(selector) : null;
            }
            
            querySelectorAll(selector) {
                return this.element ? this.element.querySelectorAll(selector) : [];
            }
        }
;


        /**
         * 模块基类 - 所有功能模块的基类
         */
        class Module {
            constructor(name, options = {}) {
                this.name = name;
                this.options = options;
                this.components = new Map();
                this.isInitialized = false;
            }
            
            // 初始化（子类可重写）
            init() {
                this.isInitialized = true;
                console.log(`模块 [${this.name}] 已初始化`);
            }
            
            // 注册组件
            registerComponent(name, component) {
                this.components.set(name, component);
                return this;
            }
            
            // 获取组件
            getComponent(name) {
                return this.components.get(name);
            }
            
            // 销毁模块
            destroy() {
                this.components.forEach(component => {
                    if (component.unmount) {
                        component.unmount();
                    }
                });
                this.components.clear();
                this.isInitialized = false;
            }
            
            // 订阅事件快捷方法
            on(event, callback) {
                return EventBus.on(`${this.name}:${event}`, callback);
            }
            
            // 触发事件快捷方法
            emit(event, data) {
                EventBus.emit(`${this.name}:${event}`, data);
            }
        }
;

        // ==================== 模块化架构核心结束 ====================

        // ==================== 模块定义 ====================
        
        /**
         * 文字检查模块
         */
        TianZhen.modules.textCheck = new (class TextCheckModule extends Module {
            constructor() {
                super('textCheck');
                this.history = new HistoryManager(50);
            }
            
            init() {
                super.init();
                
                // 订阅全局事件
                EventBus.on('state:currentModule:changed', ({ value }) => {
                    if (value === 'textCheck') {
                        this.activate();
                    } else {
                        this.deactivate();
                    }
                });
            }
            
            activate() {
                console.log('文字检查模块已激活');
                // 显示相关UI
                const container = document.getElementById('textCheckContainer');
                if (container) container.classList.remove('hidden');
            }
            
            deactivate() {
                console.log('文字检查模块已停用');
                // 隐藏相关UI
                const container = document.getElementById('textCheckContainer');
                if (container) container.classList.add('hidden');
            }
            
            // 自动保存
            autoSave() {
                const editor = document.getElementById('inputText');
                if (editor) {
                    const content = editor.innerHTML;
                    Storage.set('textCheck:autoSave', content);
                    TianZhen.setState('unsavedChanges', false);
                    console.log('文字检查内容已自动保存');
                }
            }
            
            // 加载自动保存的内容
            loadAutoSave() {
                const content = Storage.get('textCheck:autoSave');
                if (content) {
                    const editor = document.getElementById('inputText');
                    if (editor) {
                        editor.innerHTML = content;
                        // 保存到历史记录，用于复原功能
                        setTimeout(() => {
                            inputTextHistory.clear();
                            inputTextHistory.push(editor.innerHTML);
                            console.log('[自动恢复] 已保存初始状态到历史记录');
                        }, 100);
                        return true;
                    }
                }
                return false;
            }
        })();
;


        /**
         * 版本校勘模块
         */
        TianZhen.modules.collation = new (class CollationModule extends Module {
            constructor() {
                super('collation');
                this.versions = [];
                this.comparisonResult = null;
            }
            
            init() {
                super.init();
                
                EventBus.on('state:currentModule:changed', ({ value }) => {
                    if (value === 'collation') {
                        this.activate();
                    } else {
                        this.deactivate();
                    }
                });
            }
            
            activate() {
                console.log('版本校勘模块已激活');
                const container = document.getElementById('compareContainer');
                if (container) container.classList.remove('hidden');
            }
            
            deactivate() {
                console.log('版本校勘模块已停用');
                const container = document.getElementById('compareContainer');
                if (container) container.classList.add('hidden');
            }
            
            // 添加版本
            addVersion(name, content, alias = '') {
                const version = {
                    id: `version_${Date.now()}`,
                    name,
                    alias: alias || name,
                    content,
                    timestamp: Date.now()
                };
                this.versions.push(version);
                this.emit('version:added', version);
                return version;
            }
            
            // 删除版本
            removeVersion(id) {
                const index = this.versions.findIndex(v => v.id === id);
                if (index > -1) {
                    const version = this.versions.splice(index, 1)[0];
                    this.emit('version:removed', version);
                    return true;
                }
                return false;
            }
            
            // 执行比对
            compare() {
                if (this.versions.length < 2) {
                    showToast('至少需要两个版本才能比对', 'warning');
                    return null;
                }
                
                // 使用 diff_match_patch 进行比对
                const dmp = new diff_match_patch();
                const diffs = dmp.diff_main(
                    this.versions[0].content,
                    this.versions[1].content
                );
                dmp.diff_cleanupSemantic(diffs);
                
                this.comparisonResult = diffs;
                this.emit('comparison:completed', diffs);
                return diffs;
            }
        })();
;


        /**
         * OCR模块
         */
        TianZhen.modules.ocr = new (class OCRModule extends Module {
            constructor() {
                super('ocr');
                this.images = [];
                this.currentPage = 1;
                this.totalPages = 0;
            }
            
            init() {
                super.init();
                
                EventBus.on('state:currentModule:changed', ({ value }) => {
                    if (value === 'ocr') {
                        this.activate();
                    } else {
                        this.deactivate();
                    }
                });
            }
            
            activate() {
                console.log('OCR模块已激活');
                const container = document.getElementById('ocrToolContainer');
                if (container) container.classList.remove('hidden');
            }
            
            deactivate() {
                console.log('OCR模块已停用');
                const container = document.getElementById('ocrToolContainer');
                if (container) container.classList.add('hidden');
            }
            
            // 添加图片
            addImage(file) {
                const image = {
                    id: `img_${Date.now()}`,
                    file,
                    url: URL.createObjectURL(file),
                    text: '',
                    status: 'pending' // pending, processing, completed, error
                };
                this.images.push(image);
                this.emit('image:added', image);
                return image;
            }
            
            // 执行OCR
            async recognize(imageId, apiConfig) {
                const image = this.images.find(img => img.id === imageId);
                if (!image) return null;
                
                image.status = 'processing';
                this.emit('image:processing', image);
                
                try {
                    // 调用OCR API
                    const result = await this.callOCRAPI(image.file, apiConfig);
                    image.text = result.text;
                    image.status = 'completed';
                    this.emit('image:completed', image);
                } catch (error) {
                    image.status = 'error';
                    image.error = error.message;
                    this.emit('image:error', image);
                }
                
                return image;
            }
            
            // 调用OCR API（模拟）
            async callOCRAPI(file, config) {
                // 实际实现中调用OCR服务
                return new Promise((resolve) => {
                    setTimeout(() => {
                        resolve({ text: 'OCR识别结果示例' });
                    }, 1000);
                });
            }
        })();
;


        /**
         * 文献检索模块
         */
        TianZhen.modules.literature = new (class LiteratureModule extends Module {
            constructor() {
                super('literature');
                this.searchHistory = [];
                this.favorites = [];
                this.currentSource = 'kandianguji';
            }
            
            init() {
                super.init();
                
                EventBus.on('state:currentModule:changed', ({ value }) => {
                    if (value === 'literature') {
                        this.activate();
                    } else {
                        this.deactivate();
                    }
                });
                
                // 加载收藏
                this.loadFavorites();
            }
            
            activate() {
                console.log('文献检索模块已激活');
                const container = document.getElementById('literatureSearchContainer');
                if (container) container.classList.remove('hidden');
            }
            
            deactivate() {
                console.log('文献检索模块已停用');
                const container = document.getElementById('literatureSearchContainer');
                if (container) container.classList.add('hidden');
            }
            
            // 搜索
            async search(query, options = {}) {
                const searchRecord = {
                    id: `search_${Date.now()}`,
                    query,
                    source: options.source || this.currentSource,
                    timestamp: Date.now(),
                    results: []
                };
                
                this.emit('search:started', searchRecord);
                
                try {
                    // 调用搜索API
                    const results = await this.callSearchAPI(query, options);
                    searchRecord.results = results;
                    this.searchHistory.unshift(searchRecord);
                    this.emit('search:completed', searchRecord);
                } catch (error) {
                    this.emit('search:error', { search: searchRecord, error });
                }
                
                return searchRecord;
            }
            
            // 添加到收藏
            addToFavorite(item) {
                if (!this.favorites.find(f => f.id === item.id)) {
                    this.favorites.push(item);
                    this.saveFavorites();
                    this.emit('favorite:added', item);
                    return true;
                }
                return false;
            }
            
            // 保存收藏
            saveFavorites() {
                Storage.setJSON('literature:favorites', this.favorites);
            }
            
            // 加载收藏
            loadFavorites() {
                this.favorites = Storage.getJSON('literature:favorites', []);
            }
            
            // 调用搜索API（模拟）
            async callSearchAPI(query, options) {
                // 实际实现中调用各数据源API
                return new Promise((resolve) => {
                    setTimeout(() => {
                        resolve([
                            { id: 1, title: '搜索结果示例', content: '...' }
                        ]);
                    }, 500);
                });
            }
        })();
;


        /**
         * AI批处理模块
         */
        TianZhen.modules.aiBatch = new (class AIBatchModule extends Module {
            constructor() {
                super('aiBatch');
                this.tasks = [];
                this.queue = new AsyncQueue(3); // 最多3个并发
                this.isRunning = false;
            }
            
            init() {
                super.init();
                
                EventBus.on('state:currentModule:changed', ({ value }) => {
                    if (value === 'aiBatch') {
                        this.activate();
                    } else {
                        this.deactivate();
                    }
                });
            }
            
            activate() {
                console.log('AI批处理模块已激活');
                const container = document.getElementById('aiBatchPanel');
                if (container) container.classList.remove('hidden');
            }
            
            deactivate() {
                console.log('AI批处理模块已停用');
                const container = document.getElementById('aiBatchPanel');
                if (container) container.classList.add('hidden');
            }
            
            // 添加任务
            addTask(file, options = {}) {
                const task = {
                    id: `task_${Date.now()}`,
                    file,
                    options,
                    status: 'pending', // pending, processing, completed, error
                    progress: 0,
                    result: null,
                    error: null
                };
                this.tasks.push(task);
                this.emit('task:added', task);
                return task;
            }
            
            // 开始批处理
            async start() {
                if (this.isRunning) return;
                this.isRunning = true;
                
                this.emit('batch:started');
                
                const pendingTasks = this.tasks.filter(t => t.status === 'pending');
                
                for (const task of pendingTasks) {
                    this.queue.add(() => this.processTask(task));
                }
                
                // 等待所有任务完成
                await Promise.all(this.tasks.map(t => this.waitForTask(t)));
                
                this.isRunning = false;
                this.emit('batch:completed');
            }
            
            // 处理单个任务
            async processTask(task) {
                task.status = 'processing';
                this.emit('task:processing', task);
                
                try {
                    // 读取文件
                    const content = await this.readFile(task.file);
                    
                    // 调用AI处理
                    const result = await this.callAIAPI(content, task.options);
                    
                    task.result = result;
                    task.status = 'completed';
                    task.progress = 100;
                    this.emit('task:completed', task);
                } catch (error) {
                    task.error = error.message;
                    task.status = 'error';
                    this.emit('task:error', task);
                }
            }
            
            // 读取文件
            readFile(file) {
                return new Promise((resolve, reject) => {
                    const reader = new FileReader();
                    reader.onload = (e) => resolve(e.target.result);
                    reader.onerror = (e) => reject(e);
                    reader.readAsText(file);
                });
            }
            
            // 调用AI API（模拟）
            async callAIAPI(content, options) {
                // 实际实现中调用AI服务
                return new Promise((resolve) => {
                    setTimeout(() => {
                        resolve({ processed: true, content: 'AI处理结果' });
                    }, 2000);
                });
            }
            
            // 等待任务完成
            waitForTask(task) {
                return new Promise((resolve) => {
                    if (task.status === 'completed' || task.status === 'error') {
                        resolve();
                        return;
                    }
                    
                    const check = setInterval(() => {
                        if (task.status === 'completed' || task.status === 'error') {
                            clearInterval(check);
                            resolve();
                        }
                    }, 100);
                });
            }
        })();
;

        // ==================== 模块定义结束 ====================

        // 候检文本"只看标记"模式状态
        let isInputTextFilterMode = false;
;

        let inputTextOriginalHTML = '';
;

        
        // 当前悬停的标记元素
        let currentHoveredMark = null;
;

        let isActionButtonsVisible = false;
;

        
        // Move worker init to ensure lib is loaded
        window.addEventListener('load', () => {
            if (window.pdfjsLib) {
                const pdfWorkerLocal = new URL('../assets/libs/pdf.worker.min.js?v=3.11.174-mike-20261119', document.baseURI).href;
                const pdfWorkerCdn = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
                // 桌面/源码环境随包提供本地 worker；打开 PDF 时若该资源不可用会再回退到同版本 CDN。
                var useLocalWorker = !!window.__mikePdfWorkerLocalAvailable;
                pdfjsLib.GlobalWorkerOptions.workerSrc = window.__pdfWorkerSrc || (useLocalWorker ? pdfWorkerLocal : pdfWorkerCdn);
                window.__pdfWorkerSrc = pdfjsLib.GlobalWorkerOptions.workerSrc;
                console.log('[PDF.js] worker:', window.__pdfWorkerSrc);
            }
            // Initialize main input word count
            initMainInputStats();
        });
;

    
;

        // 监听来自主进程的菜单事件
        if (window.require) {
            const { ipcRenderer } = require('electron');
            const fs = require('fs');

            // 1. 打开文件
            ipcRenderer.on('open-file', (event, filePath) => {
                try {
                    const content = fs.readFileSync(filePath, 'utf-8');
                    const editor = document.getElementById('inputText');
                    if (editor) {
                        editor.innerText = content;
                        // 触发字数统计更新
                        if (typeof initMainInputStats === 'function') {
                            initMainInputStats();
                        }
                        showToast('文件已打开', 'success');
                    }
                } catch (err) {
                    console.error('读取文件失败:', err);
                    showToast('读取文件失败', 'error');
                }
            });

            // 2. 保存结果
            ipcRenderer.on('save-file', () => {
                const editor = document.getElementById('inputText');
                if (!editor) return;
                const content = editor.innerText;
                
                // 发送回主进程进行保存对话框处理
                ipcRenderer.send('request-save-dialog', content);
            });

            // 3. 页面内查找
            ipcRenderer.on('find-in-page', () => {
                // 触发浏览器内置查找 (Ctrl+F)
                // 注意：Electron 渲染进程无法直接触发系统级的 Ctrl+F 窗口，
                // 但可以调用 webContents.findInPage。这里我们简单提示用户使用快捷键，
                // 或者如果您有自定义查找框，可以在这里打开它。
                showToast('请使用 Ctrl+F 进行查找', 'info');
            });

            // 4. 打开系统配置
            ipcRenderer.on('open-settings', () => {
                if (typeof showConfigModal === 'function') {
                    showConfigModal();
                } else {
                    const settingsBtn = document.querySelector('button[onclick*="configModal"]');
                    if (settingsBtn) settingsBtn.click();
                    else if (typeof showModal === 'function') showModal('configModal');
                }
            });

            // 监听保存文件反馈
            ipcRenderer.on('save-file-feedback', (event, feedback) => {
                if (feedback.success) {
                    showToast(feedback.message, 'success');
                } else {
                    showToast(feedback.message, 'error');
                }
            });
        }
;

    
;


        const CONFIG_KEY = 'config_ocr';
;

        const OCR_UNIVERSAL_AI_CONFIG_KEY = 'ocrUniversalAiConfig';
;

        const LAST_OCR_ENGINE_SELECTION_KEY = 'mikeOcrLastEngineSelection';
;

        const MIKE_CONFIG_BACKUP_KEYS = [
            'config_check', 'v22_last_chat_provider', 'v22_last_chat_model',
            'v22_last_ocr_ai_provider', 'v22_last_ocr_ai_model',
            'v22_last_main_provider', 'v22_last_main_model', 'v22_last_batch_model',
            'v22_softwareName', 'ocrTheme', 'aiAssistantNickname',
            OCR_UNIVERSAL_AI_CONFIG_KEY, 'customPromptConfig', 'v22_prompts', 'v22_prompts_backup',
            'v22_ai_batch_concurrency_per_model', 'v22_ai_batch_concurrency_total',
            'ocrEvalScoreCfg', 'multiCollateCustomCombos', 'ocrEvalSignature',
            'mikeOcrCenterlinePostprocessOptions', 'mikeOcrInterlinearPostprocessOptions',
            'aiChatWindowState'
        ];
;

        // OCR 测评点击“标为异体”后写入的待审核分区；与正式 variantMap 分开保存。
        const OCR_EVAL_VARIANT_SUPPLEMENT_KEY = 'ocrEvalVariantSupplement';
;

        
        // --- Safe Exit Logic ---
        let currentDocFile = null;
;
 // 全局存储当前加载的文件对象
        
        window.addEventListener('beforeunload', (e) => {
            // 页面关闭前仅保存到本地存储，不再自动下载配置文件
            if (typeof userDicts !== 'undefined') {
                sSet('userDicts', JSON.stringify(userDicts));
            }
            if (typeof userRemovedDicts !== 'undefined') {
                sSet('userRemovedDicts', JSON.stringify(userRemovedDicts));
            }
        });
;


        // --- Dictionaries (Sample字词表) ---
        // 全局词库变量声明
        let scToTcMap = {};
;

        let tcToScMap = {};
;

        let variantMap = {};
;

        let oldToNewMap = {};
;

        let oneSimpleManyTraditionalRules = {};
;

        let scConfusionMap = {};
;

        let wordFailMap = {};
;

        let taiwanMap = {};
;


        // --- Global State ---
        let currentUser = null;
;

        window.addEventListener('mike-cloud-auth-state', function (event) {
            const state = event && event.detail ? event.detail : (window.__mikeCloudAuthState || {});
            const email = String((state.user && state.user.email) || '').trim();
            if (state.loggedIn === true && email) migrateLegacyUserStorage(email);
            updateLoginState();
        });
;

        let isFilterMode = false;
;

        let originalHTML = "";
;

        let errorElements = [];
;

        let currentErrorIndex = -1;
;

        
        // --- OCR Tool Logic ---
        // --- OCR Specific Logic ---
        let ocrState = {
            currentLayout: 'horz', // 默认横向布局
            isResizing: false,
            currentScale: 1.0,
            fitToPageMode: true,
            previewFitResizeBound: false,
            rotation: 0,
            panX: 0,
            panY: 0,
            currentPage: 1,
            renderedPage: 1, // 当前已同时显示图版与OCR文本的页码
            pendingPage: null, // 正在渲染的目标页，用于连续翻页
            pdfRenderToken: 0, // 只允许最新的PDF翻页请求提交到界面
            pdfRenderTask: null,
            pdf: null,
            pdfLoadingTask: null,
            pdfRangeTransport: null,
            pdfFallbackFileReader: null,
            totalPages: 1,
            history: [],
            historyIndex: -1,
            baseHistoryIndex: 0, // 初次OCR结果的位置，撤销不可越过此点
            currentFile: null,
            isRestoringLastFile: false,
            pdfTextContent: {}, // 缓存 PDF 每页的文字层
            pdfNativeTextContent: {}, // PDF.js 原生文本项，供图版文字选择层复用
            pdfTextViewports: {}, // PDF.js 原生文本层对应的预览 viewport
            pdfTextRenderTokens: {}, // 同一页只接受最新一次预览请求的文字层结果
            pdfTextSelectionMode: false, // 图像预览右键“选择复制模式”状态
            pdfTextSelectionObserver: null,
            pdfTextSelectionObserverTarget: null,
            pdfTextSelectionRenderToken: 0,
            pageResults: {}, // 按页码存储标注坐标: { pageNum: [ {text, start, end, box}, ... ] }
            pageCoordModes: {}, // 每页坐标来源：ocr 或 mock
            pageTextOrientations: {}, // 每页独立保存OCR方向，批量导出时不依赖最后一页的全局状态
            pageOcrEngines: {}, // 每页记录实际 OCR 引擎，PDF-S共用坐标处理且不再伪标成PP-OCRv6
            pageOcrText: {}, // 按页码存储OCR识别文本
            pageOcrCoordSizes: {}, // 每页 OCR 坐标自身的宽高，翻页渲染不得覆盖
            pagePreviewVpSizes: {}, // PDF预览渲染尺寸；与OCR坐标参考尺寸 pageVpSizes 分开保存
            fileLoadToken: 0, // 每次加载/移除文件递增，用于丢弃旧文件的异步 OCR 回写
            isMerged: false, // 是否已合行
            textOrientation: 'horizontal', // 文本排版样式：horizontal (横排) 或 vertical (竖排)
            manualTextOrientationPage: null, // 用户手动指定方向时仅覆盖当前页
            manualTextOrientationFileLoadToken: null,
            originalText: '', // 原始OCR结果文本（用于复原）
            currentLayout: 'horz', // 当前OCR面板布局：'horz' (横向) 或 'vert' (纵向)
            resizerInitialized: false,
            showAnnotation: true,
            currentActionType: 'page', // 主按钮当前动作类型：'page'(识别本页) | 'doc'(识别文档)
            multiRegionOcr: {
                isSelecting: false,
                startX: 0,
                startY: 0,
                regions: [],
                selectionBox: null
            },
            polygonRegion: {
                isDrawing: false,
                points: [],       // [{x, y}] vertices of the polygon
                line: null,        // SVG/div line for current unclosed edge
                overlay: null,     // container for the polygon visualization
                firstPointDot: null
            },
            singleCharBoxes: {
                isSelecting: false,
                startX: 0,
                startY: 0,
                boxes: [],
                selectionBox: null
            },
            regionOcr: {
                isSelecting: false,
                startX: 0,
                startY: 0,
                selectionBox: null,
                selectionRect: null,
                permanentBoxes: []
            },
            centerlineBookMark: null, // 全书共用的归一化版心区域
            centerlineOddMark: null, // 奇数页共用的归一化版心区域
            centerlineEvenMark: null, // 偶数页共用的归一化版心区域
            centerlinePageMarks: {}, // 各页单独设置的版心区域
            centerlineClearedPages: {}, // 清除本页标记时暂时屏蔽相应全书/单双页区域
            centerlineSelectedScope: 'book', // 下拉菜单中互斥选中的标记范围
            centerlineMarking: false,
            centerlineMarkStart: null,
            centerlineMarkScope: 'book',
            centerlineMarkPreview: null,
            excludeOcr: {
                isSelecting: false,
                startX: 0,
                startY: 0,
                currentBox: null,
                excludeRegions: [], // 存储所有排除区域 {id, left, top, width, height, element}
                selectionBox: null
            }
        };
;

        window.mikeOcrHasRecognitionResults = hasAnyOcrRecognitionResults;
;


        let ocrCloseConfirmCountdownTimer = null;
;


        window.mikeOcrHandleNativeCloseRequest = function() {
            var pdfDirty = window.mikePdfEditor && window.mikePdfEditor.hasUnsaved();
            if (!hasAnyOcrRecognitionResults() && !pdfDirty) {
                var api = window.pywebview && window.pywebview.api;
                if (api && typeof api.confirm_main_window_close === 'function') api.confirm_main_window_close();
                return true;
            }
            var modal = document.getElementById('ocrCloseConfirmModal');
            if (!modal) return false;
            var title = document.getElementById('ocrCloseConfirmTitle');
            if (title) title.textContent = pdfDirty ? '当前PDF有未导出的修改，是否确认关闭？' : '当前存在识别结果，是否确认关闭？';
            modal.style.display = 'flex';
            startOcrCloseConfirmCountdown();
            return true;
        };
;


        let currentStrictness = "Moderate";
;
 
        let currentAiOperation = null;
;
 // 用于跟踪当前的AI操作，支持取消 
        
        // AI助手相关状态
        let isChatMultiSelect = false;
;

        let selectedChatMessages = new Set();
;

        let activeMenuMessage = null;
;

        let lastCapturedSelection = "";
;
 // 记录右键点击时的选中文本
        let aiAssistantNickname = "米壳";
;
 // 默认昵称

        // New V24 States
        let isSelectionLocked = false;
;

        let lockedText = "";
;

        let lockedRange = null;
;

        let lockedHighlightSpan = null;
;

        let isCompareMode = false;
;

        let currentLoadedImage = null;
;
 // 存储当前加载的图像 Base64 数据
        let currentLoadedImageMime = null;
;

        const volcengineModelMap = {
            'ep-20260214223714-v57km': 'GLM-4.7（火山）',
            'ep-20260130173424-qt5fr': 'Kimi-K2（火山）',
            'ep-20260130173315-dfgcs': 'DeepSeek-V3.2（火山）',
            'ep-m-20251126163041-dzmwl': 'Deepseek-r1-250528（火山）',
            'ep-m-20251126143932-qs967': 'Doubao-seed-1-6-thinking-250715（多模态）',
            'ep-20260130160608-wj9ff': 'Doubao-Seed-1.6-vision（多模态）',
            'ep-20260130165838-hr9fw': 'Doubao-Seed-1.8（多模态）',
            'ep-m-20260214205002-jqp8h': 'Doubao-seed-2-0-pro-260215（多模态）',
            'doubao-seed-2-1-pro-260628': 'Doubao-Seed-2.1-Pro-260628（多模态）',
            'ep-20260214222053-ssdjz': 'Doubao-Seed-2.0-lite（多模态）',
        };
;

        const providers = {
            deepseek: { 
                url: 'https://api.deepseek.com', 
                models: [
                    { name: 'deepseek-flash', id: 'deepseek-flash' },
                    { name: 'deepseek-v4-pro', id: 'deepseek-v4-pro' },
                ]
            },
            kimchat: {
                url: 'https://api.moonshot.ai/v1',
                models: [
                    { name: 'Kimi K3.1 Pro（多模态）', id: 'kimi-k3.1-pro', multimodal: true },
                    { name: 'Kimi K3.1 Pro Highspeed（多模态）', id: 'kimi-k3.1-pro-highspeed', multimodal: true },
                    { name: 'Kimi K3（多模态）', id: 'kimi-k3', multimodal: true }
                ]
            },
            longcat: { url: 'https://api.longcat.chat/openai', models: ['LongCat-2.5'] },
            qwen: {
                url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                models: [
                    { name: 'Qwen4-Max（多模态）', id: 'qwen4-max', multimodal: true },
                    { name: 'Qwen3.8-Max（多模态）', id: 'qwen3.8-max', multimodal: true },
                    { name: 'Qwen3.8-Flash（多模态）', id: 'qwen3.8-flash', multimodal: true }
                ]
            },
            zhipu: { 
                url: 'https://open.bigmodel.cn/api/paas/v4', 
                models: [
                    { name: 'GLM-5.3', id: 'glm-5.3' },
                    { name: 'GLM-5.3-Flash（多模态）', id: 'glm-5.3-flash', multimodal: true },
                    { name: 'GLM-5.2', id: 'glm-5.2' }
                ] 
            },
            volcengine: { 
                url: 'https://ark.cn-shanghai.volces.com/api/v3', 
                models: [
                    { name: 'Doubao Seed Evolving（多模态）', id: 'doubao-seed-evolving', multimodal: true },
                    { name: 'Doubao Seed 2.1 Pro（多模态）', id: 'doubao-seed-2-1-pro-260915', multimodal: true },
                    { name: 'Doubao Seed 2.1 Lite（多模态）', id: 'doubao-seed-2-1-lite-260915', multimodal: true }
                ] 
            },
            siliconflow: {
                url: 'https://api.siliconflow.cn/v1',
                models: [
                    { name: 'DeepSeek-V4.1-Flash（硅基）', id: 'deepseek-ai/DeepSeek-V4-Flash' },
                    { name: 'GLM-5.3（硅基）', id: 'zai-org/GLM-5.3' },
                    { name: 'Kimi-K2.6（硅基，多模态）', id: 'Pro/moonshotai/Kimi-K2.6', multimodal: true }
                ]
            },
            hunyuan: {
                url: 'https://tokenhub.tencentmaas.com/v1',
                models: [
                    { name: 'Hy4 flash（多模态）', id: 'hy4-flash', multimodal: true },
                    { name: 'Hy4（多模态）', id: 'hy4', multimodal: true },
                    { name: 'Hy3', id: 'hy3' }
                ]
            },
            google: { 
                url: 'https://generativelanguage.googleapis.com/v1beta', 
                models: [
                    { name: 'Gemini 3.8 Flash（多模态）', multimodal: true, id: 'gemini-3.8-flash' },
                    { name: 'Gemini 3.7 Flash（多模态）', multimodal: true, id: 'gemini-3.7-flash' },
                    { name: 'Gemini 3.1 Pro Preview（多模态）', multimodal: true, id: 'gemini-3.1-pro-preview' }
                ] 
            },
            openai: { 
                url: 'https://api.openai.com/v1', 
                models: [
                    { name: 'GPT-6.2 Sol（多模态）', id: 'gpt-6.2-sol', multimodal: true },
                    { name: 'GPT-6.2 Astra（多模态）', id: 'gpt-6.2-astra', multimodal: true },
                    { name: 'GPT-6 Luna（多模态）', id: 'gpt-6-luna', multimodal: true }
                ] 
            },
            custom: { url: '', models: [] }
        };
;


        const defaultTools = [
            {name: "国学大师", url: "https://www.gxdq.com/", supportsQuickSearch: true, getSearchUrl: (k) => `https://www.gxdq.com/zidian/${k.charCodeAt(0).toString(16).toUpperCase()}.html`},
            {name: "汉典", url: "https://www.zdic.net/", supportsQuickSearch: true, getSearchUrl: (k) => `https://www.zdic.net/hans/${encodeURIComponent(k)}`},
            {name: "萌典", url: "https://www.moedict.tw/", supportsQuickSearch: true, getSearchUrl: (k) => `https://www.moedict.tw/~${encodeURIComponent(k)}`},
            {name: "字统", url: "https://zi.tools/", supportsQuickSearch: true, getSearchUrl: (k) => `https://zi.tools/zi/${encodeURIComponent(k)}`},
            {name: "汉语大字典", url: "https://homeinmists.ilotus.org/hd/hydzd.php", supportsQuickSearch: true, getSearchUrl: (k) => `https://homeinmists.ilotus.org/hd/hydzd.php?m=s&p=1&st=term&kw=${encodeURIComponent(k)}`},
            {name: "漢語大詞典", url: "https://homeinmists.ilotus.org/hd/hydcd.php", supportsQuickSearch: true, getSearchUrl: (k) => `https://homeinmists.ilotus.org/hd/hydcd.php?m=s&p=1&st=term&kw=${encodeURIComponent(k)}`},
            {name: "汉多字库", url: "https://humanum.arts.cuhk.edu.hk/Lexis/lexi-mf/", supportsQuickSearch: true, getSearchUrl: (k) => `https://humanum.arts.cuhk.edu.hk/Lexis/lexi-mf/search.php?word=${encodeURIComponent(k)}`},
            {name: "典津古籍", url: "https://guji.cckb.cn/", supportsQuickSearch: true, title: "须输入二字词", getSearchUrl: (k) => k.length >= 2 ? `https://guji.cckb.cn/search?q=${encodeURIComponent(k)}&mode=exact&page=1` : "https://guji.cckb.cn/"},
            {name: "中华古籍", url: "http://read.nlc.cn/thematDataSearch/toGujiIndex", supportsQuickSearch: true, getSearchUrl: (k) => `http://read.nlc.cn/allSearch/searchList?searchType=1002&showType=1&pageNo=1&searchWord=${encodeURIComponent(k)}`},
            {name: "识典古籍", url: "https://www.shidianguji.com/", supportsQuickSearch: true, getSearchUrl: (k) => `https://www.shidianguji.com/search/${encodeURIComponent(k)}`},
            {name: "百度网盘", url: "https://pan.baidu.com", supportsQuickSearch: true, getSearchUrl: (k) => `https://pan.baidu.com/disk/main#/index?category=all&search=${encodeURIComponent(k)}`},
            {name: "百度搜索", url: "https://www.baidu.com", supportsQuickSearch: true, getSearchUrl: (k) => `https://www.baidu.com/s?wd=${encodeURIComponent(k)}`},
            {name: "以观书法", url: "https://web.ygsf.com/"},
            {name: "米壳检索", url: "https://wxjs.gujimi.cn/"},
            {name: "书法迷", url: "http://www.shufami.com/"},
            {name: "古诗文断句", url: "https://seg.shenshen.wiki/"},
            {name: "吾与点断句", url: "http://wyd.kvlab.org/#/BiaoDian"},
            {name: "搜韵网", url: "https://sou-yun.cn/AllusionInfer.aspx"},
            {name: "搜韵繁简", url: "https://sou-yun.cn/STConvert.aspx"},
            {name: "知识图谱", url: "https://cnkgraph.com/"},
            {name: "説文諸本", url: "https://homeinmists.ilotus.org/shuowen/find.php"},
            {name: "异体字典", url: "https://dict.variants.moe.edu.tw/"},
            {name: "全字库", url: "https://www.cns11643.gov.tw/"},
            {name: "古籍印刷字", url: "https://homeinmists.ilotus.org/docs/Standard_glyph_list2.php"},
            {name: "部件检字", url: "http://www.xueheng.net/WordFinder.htm"},
            {name: "万年历", url: "https://www.zdic.net/ts/fulu/wnl/"},
            {name: "文言分级", url: "https://actc.shenshen.wiki/"},
            {name: "历时语料库", url: "https://corpus.shenshen.wiki/"},
            {name: "上图文本分析", url: "https://www.wenxianxue.cn/daohang/673.html"},
            {name: "学衡文本对勘", url: "http://guji.xueheng.net/"},
            {name: "古文献分析", url: "https://ca.pkudh.net/"},
            {name: "九歌类义句", url: "https://jiuge.thunlp.org/souqi/#/"},
            {name: "OpenCC转字", url: "https://opencc.js.org/converter?config=s2t"},
            {name: "龙猫AI", url: "https://longcat.chat/"},
            {name: "书格网", url: "https://www.shuge.org/meet/"},
            {name: "奎章阁", url: "https://www.wenxianxue.cn/list.html"},
            {name: "书同文汉字", url: "https://hanzi.unihan.com.cn/"},
            {name: "白云汇典", url: "https://homeinmists.ilotus.org/osa/"},
            {name: "小学堂", url: "https://xiaoxue.iis.sinica.edu.tw/"},
            {name: "AI太炎", url: "https://t.shenshen.wiki/llm"},
            {name: "如是古籍", url: "https://guji.rushi-ai.net/"},
            {name: "古籍酷", url: "https://www.gj.cool/"},
            {name: "看典OCR", url: "https://kandianguji.com/shuzihua?page_mode=pdf_file"},
            {name: "白描OCR", url: "https://web.baimiaoapp.com/"},
            {name: "慧眼OCR", url: "https://dzcj.unihan.com.cn/Ocr"},
            {name: "古联OCR", url: "https://ocr.ancientbooks.cn/singleindex"},
            {name: "中研院OCR", url: "https://ocr.ascdc.tw/index.php"},
            {name: "汉文OCR", url: "http://ocr.histchina.cn/pro1.php"},
            {name: "云聪OCR", url: "https://guji.yuncong-ai.com/"},
            {name: "Paddle OCR", url: "https://aistudio.baidu.com/paddleocr"},
            {name: "典校大师", url: "https://ldkacla-canonmaster.hf.space/"},
            {name: "周渊网站", url: "https://texta.studio/"},
            {name: "阿虚储物", url: "https://axutongxue.com/"}
        ];
;
;
;


        // --- DOM Elements ---
        const els = {
            configModal: document.getElementById('configModal'),
            aboutModal: document.getElementById('aboutModal'), chatWindow: document.getElementById('aiChatWindow'),
            dictMaintainModal: document.getElementById('dictMaintainModal'),
            userInfo: document.getElementById('userInfo'), userStatusDot: document.getElementById('userStatusDot'),
            usernameDisplay: document.getElementById('usernameDisplay'), inputText: document.getElementById('inputText'),
            outputArea: document.getElementById('outputArea'), modeDesc: document.getElementById('modeDesc'),
            leftPane: document.getElementById('leftPane'), resizer: document.getElementById('resizer'),
            loading: document.getElementById('loadingOverlay'), navControls: document.getElementById('navControls'),
            stats: document.getElementById('stats'), count: document.getElementById('count'),
            errorIndex: document.getElementById('errorIndex'), suspectToggleContainer: document.getElementById('suspectToggleContainer'),
            variantToggleContainer: document.getElementById('variantToggleContainer'),
            toggleSuspects: document.getElementById('toggleSuspects'), filterSentencesBtn: document.getElementById('filterSentencesBtn'),
            toggleVariants: document.getElementById('toggleVariants'),
            placeholderText: document.getElementById('placeholderText'), aiGrid: document.getElementById('aiGrid'),
            aiProgressBar: document.getElementById('aiProgressBar'), topAiButtons: document.getElementById('topAiButtons'),
            topCheckPanel: document.getElementById('topCheckPanel'), fileNameDisplay: document.getElementById('fileNameDisplay'),
            compareContainer: document.getElementById('compareContainer'), compareToggleBtn: document.getElementById('compareToggleBtn'),
            lockSelectionBtn: document.getElementById('lockSelectionBtn'), lockIcon: document.getElementById('lockIcon'),
            dropZone: document.getElementById('dropZone'), dragOverlay: document.getElementById('dragOverlay'),
            undoBtn: document.getElementById('undoBtn'), redoBtn: document.getElementById('redoBtn'),
            fontSizeUpBtn: document.getElementById('fontSizeUpBtn'), fontSizeDownBtn: document.getElementById('fontSizeDownBtn'),
            collationFontSizeUpBtn: document.getElementById('collationFontSizeUpBtn'), 
            collationFontSizeDownBtn: document.getElementById('collationFontSizeDownBtn')
        };
;


        // --- Undo/Redo History Management ---
        let history = [];
;

        let historyIndex = -1;
;

        const MAX_HISTORY = 50;
;


        // 键盘快捷键
        document.addEventListener('keydown', (e) => {
            if (e.ctrlKey && e.key === 'z' && !e.shiftKey) {
                e.preventDefault();
                undo();
            } else if ((e.ctrlKey && e.key === 'y') || (e.ctrlKey && e.shiftKey && e.key === 'z')) {
                e.preventDefault();
                redo();
            }
        });
;


       // --- Initialization ---
        window.onload = async () => {
            try {
                // 首先加载词库
                console.log('[初始化] 开始加载词库...');
                await loadDictionaries();
                console.log('[初始化] 词库加载完成');
                
                // 然后执行其他初始化
                let legacyUserName = '';
                try {
                    const savedLocalUser = JSON.parse(localStorage.getItem('v22_user') || 'null');
                    legacyUserName = String((savedLocalUser && (savedLocalUser.email || savedLocalUser.username)) || '').trim();
                } catch (_) {}
                if (!legacyUserName) legacyUserName = String(localStorage.getItem('v22_last_user') || '').trim();
                if (legacyUserName) migrateLegacyUserStorage(legacyUserName);
                localStorage.removeItem('v22_user');
                localStorage.removeItem('v22_last_user');
                localStorage.removeItem('mikeocr_email_users_v1');
                currentUser = null;
                updateLoginState();
                console.log('[初始化] 本地账号已停用；云端登录仅用于配置同步，未登录不影响软件功能');

                // 在当前用户确定后读取 OCR 测评异体字增补区，避免误读成未登录用户的本地数据。
                try {
                    if (typeof loadOcrEvalVariantSupplement === 'function') loadOcrEvalVariantSupplement();
                } catch (e) {
                    console.warn('[初始化] OCR测评异体字增补区恢复失败:', e);
                }
                
                // 恢复保存的头像（在currentUser初始化之后）
                try { restoreSavedAvatar(); } catch(e) { console.warn('[初始化] restoreSavedAvatar 不可用:', e.message); }
                
                // 加载配置
                console.log('[初始化] 开始加载配置...');
                loadConfig();
                console.log('[初始化] 配置加载完成');

                // 当前精简构建固定以普通 OCR 模式启动，并纠正历史配置中自动进入 AI 研读/测评模式的设置
                setTimeout(function(){ switchOcrMode('mike'); }, 100);

                // 加载软件名称
                loadSoftwareName();
                // 升级后首次启动将默认主题迁移为“青简”；之后继续恢复用户主动选择的主题。
                var themeDefaultMigrationKey = 'mike_default_theme_qingjian_v1';
                if (sGet(themeDefaultMigrationKey) !== '1') {
                    sSet('ocrTheme', 'qingjian');
                    sSet(themeDefaultMigrationKey, '1');
                }
                var savedTheme = sGet('ocrTheme') || 'qingjian';
                if (savedTheme !== 'light' && savedTheme !== 'dark' && savedTheme !== 'scholar' && savedTheme !== 'print' && savedTheme !== 'qingjian') savedTheme = 'qingjian';
                (function(theme) {
                    var p = document.getElementById('ocrToolPanel');
                    if (p) { p.classList.add('theme-' + theme); document.body.classList.add('theme-' + theme); }
                    if (typeof setTheme === 'function') setTheme(theme);
                })(savedTheme);

                // 无论是否有配置，都更新一次AI模型选择器（确保主页模型框显示正确）
                updateChatModelSelector();
                console.log('[初始化] 已更新AI模型选择器');
                
                // 自动打开文字识别界面
                setTimeout(() => {
                    openOcrTool();
                }, 100);




                // 初始化字号控制
                initFontSizeScaling();
                initOcrFontSizeScaling();
                initCollationFontSizeScaling();
                initDropdowns();
                if (typeof initCollationStatsObservers === 'function') initCollationStatsObservers();

                // 修复Font Awesome图标显示问题
                fixFontAwesomeIcons();
                
                initAiChatWindow(); // 初始化 AI 助手窗口并恢复状态
                updateModelOptions();
                if (typeof renderTools === 'function') renderTools();
                if (typeof setupDragDrop === 'function') setupDragDrop();
                if (typeof syncChatHeaderAvatar === 'function') syncChatHeaderAvatar();
                
                // 页面加载完成后，尝试恢复上次处理的文档（根据时间戳判断）
                const autoSavedFileName = sGet('autoSavedFileName');
                const autoSavedFileTime = sGet('autoSavedFileTime');
                const lastFileName = sGet('lastLoadedFileName');
                const lastFileTime = sGet('lastLoadedFileTime');
                
                // 根据时间戳判断哪个文档是最后处理的
                let fileNameToShow = null;
                let fileSource = '';
                
                if (autoSavedFileName && lastFileName) {
                    // 两者都存在，比较时间戳
                    const autoTime = autoSavedFileTime ? new Date(autoSavedFileTime).getTime() : 0;
                    const lastTime = lastFileTime ? new Date(lastFileTime).getTime() : 0;
                    
                    if (autoTime >= lastTime) {
                        fileNameToShow = autoSavedFileName;
                        fileSource = '自动保存';
                    } else {
                        fileNameToShow = lastFileName;
                        fileSource = '上次打开';
                    }
                } else if (autoSavedFileName) {
                    fileNameToShow = autoSavedFileName;
                    fileSource = '自动保存';
                } else if (lastFileName) {
                    fileNameToShow = lastFileName;
                    fileSource = '上次打开';
                }
                
                if (fileNameToShow) {
                    updateFileNameDisplay(fileNameToShow);
                    console.log('[初始化] 已恢复' + fileSource + '的文档名称：' + fileNameToShow);
                }

                console.log('[初始化] 软件加载完成，可以开始使用');
            } catch (error) {
                console.error('[初始化] 出错:', error);
                // 继续运行，不阻止用户使用
                updateLoginState();
            } finally {
                if (typeof window.__mikeFinishStartup === 'function') window.__mikeFinishStartup();
            }
        };
;


        // 白名单只控制入口显隐；不禁用或拦截 PLO/OEV 功能本身。
        const PLO_OEV_ACCESS_EMAIL = '';
;


        var aboutHelpHeightResizeTimer = null;
;

        window.addEventListener('resize', scheduleAboutModalHelpHeight);
;


        const aboutBtn = document.getElementById('aboutBtn');
;

        if (aboutBtn) aboutBtn.onclick = openAboutModal;
;


        // --- Input Handling & Selection Lock ---
        // 触发文本检查（字数统计和placeholder显示由initMainInputStats处理）
        if (els.inputText) els.inputText.addEventListener('input', () => {
            const hasText = els.inputText.innerText.trim().length > 0;
            if(hasText && !isCompareMode) {
                executeCheck();
            }
        });
;


        // 翻页同步诊断仅输出短摘要；完整 OCR 正文不会写入日志。
        window.__mikeOcrPageSyncLogs = window.__mikeOcrPageSyncLogs || [];
;

        window.getMikeOcrPageSyncLogs = function() {
            return JSON.stringify(window.__mikeOcrPageSyncLogs || [], null, 2);
        };
;

        window.copyMikeOcrPageSyncLogs = function() {
            var logs = window.getMikeOcrPageSyncLogs();
            if (navigator.clipboard && navigator.clipboard.writeText) {
                return navigator.clipboard.writeText(logs).then(function() {
                    console.info('[OCR页同步] 最近日志已复制到剪贴板');
                    return true;
                }).catch(function() { return logs; });
            }
            return logs;
        };
;


        var ocrDisplayedPageObserver = null;
;


        var _ocrStatusFitFrame = 0;
;

        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', initOcrStatusBarFit, { once: true });
        } else {
            setTimeout(initOcrStatusBarFit, 0);
        }
;


        // 各OCR引擎/模型实测耗时映射（秒）
        var OCR_EXPECTED_SECONDS = {
            '百度OCR': 2, '看典 OCR': 16.5, '看典OCR-v2': 16.5, '看典-beta': 16.5, '看典-default': 16.5, '认字儿OCR': 20, 'mineru': 18, 'kandian beta': 16.5, 'kandian default': 16.5, 'kandian': 16.5, 'baidu': 2, 'renzier': 20, 'firered': 12, 'FireRed OCR': 12, 'FireRed-OCR': 12,
            'PaddleOCR-Mix': 35, 'PaddleOCR-VL-1.8': 8, 'PaddleOCR-VL-1.6': 16, 'PaddleOCR-VL-1.8包年': 5, 'PaddleOCR-VL-1.8（套餐）': 5,
            'PP-OCRv6（本地m-精确）': 42.5, 'PP-OCRv6（本地m-均衡）': 22.5, 'PP-OCRv6（本地s-极速）': 6,
            'PP-OCRv6 (本地)': 42.5, 'ppocr_v6_local': 42.5, 'PP-OCRv6': 16,
            'PaddleOCR': 5,
            'Doubao-seed-1-6-thinking-250715': 55, 'Doubao-Seed-1.6-vision': 45, 'Doubao-Seed-1.8': 35, 'Doubao-Seed-2.0-lite': 45, 'Doubao-seed-2-0-pro-260215': 78, 'Doubao-Seed-2.1-Pro-260628': 90, 'doubao-seed-2-1-pro-260628': 90,
            'Gemini 2.5 Flash': 25, 'Gemini 3 Flash': 20, 'Gemini 3 Pro': 10, 'Gemini 3.1 Pro': 11,
            'Gemini 2.5 Pro': 30, 'Gemini 2.0': 15, 'Gemini 1.5': 15,
            'GLM-5V-Turbo': 28, 'glm-5v-turbo': 28, 'GLM-OCR': 3, 'glm-ocr': 3, 'GLM-4V': 40, 'GLM-4-Plus': 50,
            'Qwen3.7 Plus': 45, 'qwen3.7-plus': 45, 'Qwen3.6-Plus': 45, 'qwen3.6-plus': 45, 'Qwen3 VL Plus': 10, 'qwen3-vl-plus': 10, 'Qwen3.5 OCR': 10, 'qwen3.5-ocr': 10, 'Qwen3.5 Plus': 30, 'qwen3.5-plus': 30, 'Qwen VL OCR': 10, 'qwen-vl-ocr': 10, 'Qwen3.5 Omni Flash': 8, 'qwen3.5-omni-flash': 8, 'Qwen3.5 Omni Plus': 12, 'qwen3.5-omni-plus': 12,
            'Kimi-K2.6': 45, 'Kimi K2.6': 45, 'KimiK26': 45, 'KimiK2.6': 45,
            'Qwen3-VL': 10,
            'Hy4 flash': 7.5, 'hy4-flash': 7.5, 'Hy4': 11.5, 'HY4': 11.5, 'hy4': 11.5,
            'hy-vision-2.0-instruct': 20, 'hy3-preview': 8,
            'deepseek-flash': 6.5, 'DeepSeek Flash': 6.5,
            'GPT-4o': 15, 'GPT-4-Turbo': 20
        };
;

        var OCR_EXPECTED_RANGES = {
            '看典 OCR': [3, 30], '看典OCR': [3, 30], 'kandian': [3, 30],
            'Hy4 flash': [5, 10], 'hy4-flash': [5, 10],
            'Hy4': [8, 15], 'HY4': [8, 15], 'hy4': [8, 15],
            'PaddleOCR-Mix': [10, 60], 'PaddleOCR-VL-1.8': [2, 15], 'PaddleOCR-VL-1.6': [2, 30], 'PP-OCRv6': [2, 30],
            'DeepSeek Flash': [3, 10], 'deepseek-flash': [3, 10]
        };
;

        // 通用的预计时间默认值（未匹配到的引擎）
        var OCR_DEFAULT_EXPECTED_SECONDS = 15;
;


        var _ocrTimePoller = null;
;

        var _ocrProgressDone = false;
;

        var _ocrProgressFloor = 0;
;

        var _ocrProgressOperationId = '';
;

        var _ocrAiProgressActive = false;
;

        var _ocrAiProgressExpectedChars = 1;
;

        var _ocrAiProgressDisplayed = 0;
;

        var _ocrAiProgressTarget = 0;
;

        var _ocrAiProgressPaintTimer = null;
;


        var _ocrHistoryTimer = null;
;


        var LOCAL_PPOCR_PROFILE_INFO = {
            accurate: { label: '精确（Medium）', engineName: 'PP-OCRv6（本地m-精确）', side: 1500, expected: 42.5, expectedRange: [25, 60] },
            balanced: { label: '均衡（Medium，宽度≤920）', engineName: 'PP-OCRv6（本地m-均衡）', side: 920, expected: 22.5, expectedRange: [15, 30] },
            fast: { label: '极速（Small，宽度≤600）', engineName: 'PP-OCRv6（本地s-极速）', side: 600, expected: 6, expectedRange: [2, 10] }
        };
;


        var _cjkFontBytes = null;
;


        var _mikeAppDownloadRecordEndpoint = 'http://127.0.0.1:8082/api/mike-app-downloads/v2';
;

        var _mikeRecentAppDownloads = new Map();
;

        try { localStorage.removeItem('mikeOcrDownloadHistoryV1'); } catch (error) {}
;


        (function installMikeAppDownloadTracker() {
            var anchorPrototype = window.HTMLAnchorElement && window.HTMLAnchorElement.prototype;
            if (!anchorPrototype || anchorPrototype.__mikeAppDownloadTrackerInstalled) return;
            var nativeClick = anchorPrototype.click;
            try {
                anchorPrototype.click = function() {
                    try {
                        var filename = this.getAttribute('download') || this.download;
                        if (filename) _mikeRecordAppDownload(filename);
                    } catch (error) {}
                    return nativeClick.apply(this, arguments);
                };
                anchorPrototype.__mikeAppDownloadTrackerInstalled = true;
            } catch (error) {}
            document.addEventListener('click', function(event) {
                var target = event.target;
                var anchor = target && target.closest ? target.closest('a[download]') : null;
                if (anchor) _mikeRecordAppDownload(anchor.getAttribute('download') || anchor.download);
            }, true);
        })();
;


        var _mikeDownloadContextMenu = null;
;


        document.addEventListener('pointerdown', function(event) {
            if (_mikeDownloadContextMenu && !_mikeDownloadContextMenu.contains(event.target)) {
                _mikeCloseDownloadContextMenu();
            }
        }, true);
;


        document.addEventListener('keydown', function(event) {
            if (event.key === 'Escape') {
                if (_mikeDownloadContextMenu) {
                    _mikeCloseDownloadContextMenu();
                    return;
                }
                var modal = document.getElementById('downloadCenterModal');
                if (modal && modal.style.display === 'flex') closeDownloadCenter();
            }
        });
;

    
;

        // 初始化 marked.js 自定义渲染器（加保护，防止CDN加载失败导致后续代码中断）
        try {
            if (typeof marked !== 'undefined' && marked.Renderer) {
                const renderer = new marked.Renderer();
                const originalImageRenderer = renderer.image.bind(renderer);
                renderer.image = function(href, title, text) {
                    // 为 AI 生成的图片增加点击事件
                    // 使用 this.src 避免在 onclick 中重复超长 Base64 字符串，提高性能并防止 HTML 属性截断
                    return `<div class="ai-generated-img-container my-2">
                                <img src="${href}" alt="${text || 'AI生成的图片'}"
                                     onclick="openImageViewer(this.src)"
                                     class="cursor-zoom-in rounded shadow-md hover:shadow-lg transition-shadow max-w-full h-auto border border-slate-200">
                            </div>`;
                };
                marked.setOptions({ renderer: renderer });
            } else {
                // marked.js 异步加载，未就绪时使用默认渲染（不影响功能）
            }
        } catch (e) {
            console.warn('[AI助手] marked.js 初始化失败，不影响其他功能:', e);
        }
;


        // 图片查看器逻辑
        let viewerScale = 1;
;

        let isPanning = false;
;

        let startX, startY, translateX = 0, translateY = 0;
;


        window.addEventListener('mousemove', (e) => {
            if (!isPanning) return;
            translateX = (e.clientX - startX) / viewerScale;
            translateY = (e.clientY - startY) / viewerScale;
            updateViewerTransform();
        });
;


        window.addEventListener('mouseup', () => {
            isPanning = false;
        });
;


        // 滚轮缩放
        const viewerModal = document.getElementById('imageViewerModal');
;

        if (viewerModal) {
            viewerModal.addEventListener('wheel', (e) => {
                e.preventDefault();
                const delta = e.deltaY > 0 ? -0.1 : 0.1;
                zoomImageViewer(delta);
            }, { passive: false });
        }
;


        (function bindOcrPreviewWheelControls() {
            if (document.documentElement.dataset.ocrPreviewWheelBound === '1') return;
            document.documentElement.dataset.ocrPreviewWheelBound = '1';
            var lastPageWheelAt = 0;
            // Capture the gesture before the preview area's native scrolling consumes it.
            document.addEventListener('wheel', function(event) {
                const previewArea = document.getElementById('ocrPreviewArea');
                if (!previewArea || !previewArea.contains(event.target)) return;
                if (event.target && event.target.closest && event.target.closest('#ocrPreviewBottomControls, #ocrZoomControls, button, input, select, textarea')) return;
                const hasPreviewImage = !!document.querySelector('#ocrImageContainer #ocrMainImage, #ocrImageContainer img, #ocrImageContainer canvas');
                if (!hasPreviewImage) return;

                if (event.ctrlKey) {
                    event.preventDefault();
                    event.stopPropagation();
                    if (event.deltaY < 0) ocrZoomIn();
                    else if (event.deltaY > 0) ocrZoomOut();
                    return;
                }
                if (event.metaKey || !event.deltaY || (Number(ocrState.totalPages) || 1) <= 1) return;

                event.preventDefault();
                event.stopPropagation();
                var now = Date.now();
                if (now - lastPageWheelAt < 220) return;
                var currentPage = Number(ocrState.pendingPage || getDisplayedOcrPageNumber()) || 1;
                if (event.deltaY < 0 && currentPage <= 1) return;
                if (event.deltaY > 0 && currentPage >= Number(ocrState.totalPages || 1)) return;
                lastPageWheelAt = now;
                if (event.deltaY < 0) ocrPrevPage();
                else ocrNextPage();
            }, { capture: true, passive: false });
        })();
;


        // 大图显示浮窗
        var _ocrLargeViewerScale = 1;
;

        var _ocrLargeViewerPanX = 0;
;

        var _ocrLargeViewerPanY = 0;
;

        // 大图显示拖拽
        document.addEventListener('DOMContentLoaded', function() {
            var titleBar = document.getElementById('ocrLargeViewerTitle');
            var viewer = document.getElementById('ocrLargeViewer');
            if (!titleBar || !viewer) return;
            var isDrag = false, startX, startY, startLeft, startTop;
            titleBar.addEventListener('mousedown', function(e) {
                if (e.target.tagName === 'BUTTON') return;
                isDrag = true;
                var rect = viewer.getBoundingClientRect();
                startX = e.clientX; startY = e.clientY;
                startLeft = rect.left; startTop = rect.top;
                document.body.style.cursor = 'move';
                viewer.style.transition = 'none';
            });
            document.addEventListener('mousemove', function(e) {
                if (!isDrag) return;
                var newLeft = startLeft + e.clientX - startX;
                var newTop = startTop + e.clientY - startY;
                // 确保弹窗不超出视口顶部
                if (newTop < 0) newTop = 0;
                viewer.style.left = newLeft + 'px';
                viewer.style.top = newTop + 'px';
            });
            document.addEventListener('mouseup', function() {
                if (!isDrag) return;
                isDrag = false;
                document.body.style.cursor = '';
            });
        });
;


        // 切换OCR视图布局
        var ocrLeftPanelCollapsed = false;
;

        // 当前精简构建不包含 OCR 测评面板；保留最小状态对象以兼容旧配置。
        var ocrEvalState = { mode: 'hidden' };
;

        // 阅读器分栏状态与测评页面隔离；线条只作为图像覆盖层绘制，不改动原始页面。
        var ocrReaderDividerState = {
            pageKey: '', documentKey: '', host: null, overlay: null, observer: null,
            dividers: { horizontal: [], vertical: [] }, readingOrder: [],
            dividerElements: [], readingOrderLabels: [],
            isDrawingDivider: false, dividerMode: null, dividerPreviewLine: null,
            isSettingReadingOrder: false, modeContainer: null, draggingDivider: null,
            actionApplyToDocument: false, readingOrderBeforeSetting: null
        };
;

        var ocrReaderDividerPageStates = Object.create(null);
;



        // 当前精简构建保留主页 OCR 与 AI 古文研读两种视图。
        var plocrState = { visible: false };
;

        var ocrEvalState = { mode: 'hidden' };
;


        var ocrPreviewFitRequestId = 0;
;


        // ====== 主题系统 ======
        var currentTheme = 'qingjian';
;


        // AI引擎和OCR引擎下拉框悬停展开
        var _aiDdTimer = null, _ocrDdTimer = null;
;

        // 监听ESC键退出全屏，自动恢复按钮文字
        document.addEventListener('fullscreenchange', function() {
            var btn = document.getElementById('ocrFullScreenBtn');
            if (btn) {
                btn.innerText = document.fullscreenElement ? '退出全屏' : '全屏';
            }
        });
;


        // 监听全屏变化，处理 Esc 键退出全屏的情况
        document.addEventListener('fullscreenchange', () => {
            const btn = document.getElementById('ocrFullScreenBtn');
            if (btn) {
                if (document.fullscreenElement) {
                    btn.innerText = '退出全屏';
                } else {
                    btn.innerText = '全屏';
                }
            }
        });
;


        // --- OCR 剪贴板粘贴支持 ---
        window.addEventListener('paste', (e) => {
            const ocrPanel = document.getElementById('ocrToolPanel');
            // 改进可见性检测：同时检查 classList 和 computedStyle
            const isOcrVisible = ocrPanel && (
                ocrPanel.style.display === 'flex' || 
                (!ocrPanel.classList.contains('hidden') && getComputedStyle(ocrPanel).display !== 'none')
            );
            
            console.log('[Paste] 触发粘贴事件, OCR面板可见性:', isOcrVisible);
            
            // 仅在 OCR 面板可见时处理
            if (!isOcrVisible) return;
            
            const clipboardData = e.clipboardData || window.clipboardData;
            if (!clipboardData) {
                console.log('[Paste] 无剪贴板数据');
                return;
            }

            let handled = false;

            // 1. 检查 files 属性 (通常用于从文件管理器复制的文件)
            if (clipboardData.files && clipboardData.files.length > 0) {
                console.log(`[Paste] 发现 ${clipboardData.files.length} 个文件`);
                for (let i = 0; i < clipboardData.files.length; i++) {
                    const file = clipboardData.files[i];
                    console.log(`[Paste] 检查文件: ${file.name}, 类型: ${file.type}`);
                    const isImage = file.type.startsWith('image/');
                    const isPdf = file.type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf');
                    
                    if (isImage || isPdf) {
                        console.log(`[Paste] 识别到支持的文件: ${file.name}`);
                        processOcrFile(file);
                        handled = true;
                        break;
                    }
                }
            }

            // 2. 如果 files 没处理，检查 items (支持图片流、截图等)
            if (!handled && clipboardData.items) {
                console.log(`[Paste] 检查 items, 数量: ${clipboardData.items.length}`);
                for (let i = 0; i < clipboardData.items.length; i++) {
                    const item = clipboardData.items[i];
                    console.log(`[Paste] Item ${i}: kind=${item.kind}, type=${item.type}`);
                    
                    if (item.kind === 'file') {
                        const blob = item.getAsFile();
                        if (!blob) continue;
                        
                        const isImage = item.type.indexOf('image') !== -1;
                        const isPdf = item.type === 'application/pdf' || (blob.name && blob.name.toLowerCase().endsWith('.pdf'));
                        
                        if (isImage || isPdf) {
                            console.log(`[Paste] 从 Item 识别到支持的类型: ${item.type}`);
                            let fileName = blob.name || `pasted_file_${Date.now()}.${isImage ? 'png' : 'pdf'}`;
                            const file = new File([blob], fileName, { type: blob.type || (isImage ? 'image/png' : 'application/pdf') });
                            processOcrFile(file);
                            handled = true;
                            break;
                        }
                    }
                }
            }
            
            if (handled) {
                console.log('[Paste] 粘贴处理成功，阻止冒泡');
                e.preventDefault();
                e.stopPropagation();
            } else {
                console.log('[Paste] 未识别到支持的文件或图片');
            }
        });
;


        // 窗口大小改变时重新调整文件名显示
        window.addEventListener('resize', () => {
            const el = document.getElementById('ocrFileName');
            if (el && el.textContent !== '未加载文件') {
                // 优先使用 ocrState 中存储的原始文件名
                const name = ocrState.currentFile?.name || el.textContent.replace(/\s\(\d+\.?\d*MB\)$/, '');
                const size = ocrState.currentFile?.size;
                updateOcrFileNameDisplay(name, size);
            }
            // 工具栏英文按钮竖排状态随窗口宽度重新计算
            if (typeof ocrUpdateBtnVert === 'function') ocrUpdateBtnVert();
            var previewContent = document.querySelector('.ocr-panel-content');
            if (previewContent && previewContent.classList.contains('reader-right-collapsed')) {
                scheduleOcrImagePreviewFit();
            }
        });
;


        var ocrPageHoldState = {
            active: false,
            direction: 0,
            button: null,
            targetPage: 1,
            timerId: null,
            repeatId: null,
            hideBadgeId: null,
            clearClickId: null,
            rendering: false,
            suppressClickButton: null
        };
;

        var ocrPageHoldControlsBound = false;
;


        // 页码控件和两侧浮动箭头始终可用；初始化必须覆盖工具栏首次打开之前的交互。
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', function() {
                initOcrPageInput();
                initOcrPageHoldControls();
            }, { once: true });
        } else {
            initOcrPageInput();
            initOcrPageHoldControls();
        }
;


        // 点击页面其他地方关闭菜单
        document.addEventListener('click', (e) => {
            const ttsMenu = document.getElementById('ocrTtsMenu');
            if (!ttsMenu || ttsMenu.style.display !== 'block') return;
            const ttsArrow = document.getElementById('ocrTtsMenuToggle');
            if (ttsMenu.contains(e.target) || (ttsArrow && ttsArrow.contains(e.target))) return;
            ttsMenu.style.display = 'none';
            ttsMenu.classList.add('hidden');
            ttsMenu.dataset.openedByHover = 'false';
            if (ttsArrow) ttsArrow.setAttribute('aria-expanded', 'false');
        }, true);
;

        document.addEventListener('click', (e) => {
            const menus = document.querySelectorAll('.ocr-dropdown-content');
            const persistentTtsMenu = document.getElementById('ocrTtsMenu');
            menus.forEach(menu => {
                // 朗读菜单只在点击菜单本身/按钮外部时关闭，面板内部控件点击保持展开。
                if (menu === persistentTtsMenu) {
                    var ttsArrow = document.getElementById('ocrTtsMenuToggle');
                    if ((menu && menu.contains(e.target)) || (ttsArrow && ttsArrow.contains(e.target))) return;
                }
                if (menu) menu.style.display = 'none';
            });

            // 关闭宽严度下拉框
            const strictnessOptions = document.getElementById('strictnessOptions');
            const strictnessDisplay = document.getElementById('strictnessDisplay');
            if (strictnessOptions && !strictnessOptions.contains(e.target) && !strictnessDisplay.contains(e.target)) {
                strictnessOptions.classList.add('hidden');
            }

            // 关闭AI引擎下拉框 (如果点击外部)
            const chatModelOptions = document.getElementById('chatModelOptions');
            const chatModelDisplay = document.getElementById('chatModelDisplay');
            if (chatModelOptions && !chatModelOptions.contains(e.target) && !chatModelDisplay.contains(e.target)) {
                chatModelOptions.classList.add('hidden');
            }
        });
;



        // ===================== PDF-S debug helpers =====================
        // Global on purpose: OCR-stage logs and PDF-export logs both use these helpers.
        window.pdfsDbgSample = window.pdfsDbgSample || function(items, n) {
            try {
                return (items || []).slice(0, n || 12).map(function(it, idx){
                    var b = it && it.box ? it.box : {};
                    return {i:idx, text:it && it.text, start:it && it.start, end:it && it.end,
                        left:Math.round((b.left||0)*10)/10, top:Math.round((b.top||0)*10)/10,
                        width:Math.round((b.width||0)*10)/10, height:Math.round((b.height||0)*10)/10};
                });
            } catch(e) { return []; }
        };
;

        window.pdfsDbgFindText = window.pdfsDbgFindText || function(items, needle) {
            try {
                if (!needle) return [];
                var out = [];
                for (var i = 0; i < (items || []).length; i++) {
                    if (String(items[i].text || '').indexOf(needle) >= 0) {
                        var b = items[i].box || {};
                        out.push({i:i, text:items[i].text, start:items[i].start, end:items[i].end,
                            left:b.left, top:b.top, width:b.width, height:b.height});
                        if (out.length >= 12) break;
                    }
                }
                return out;
            } catch(e) { return []; }
        };
;

        window.pdfsDbgJson = window.pdfsDbgJson || function(label, obj) {
            try { console.log(label + ' ' + JSON.stringify(obj)); }
            catch(e) { console.log(label + ' <json failed>', e); }
        };
;


        // 全局 AbortController 用于取消 AI 操作
        let ocrAbortController = null;
;


        // 全局取消标志
        var _ocrCancelled = false;
;


        let _ocrNotePopoverTimer = null;
;

 
        // --- OCR Selection Tracker ---
        let lastOcrSelection = { text: '', range: null };
;


        var ocrUniversalAiRunning = false;
;


        // Track every active AI request so the toolbar model selector remains locked
        // even for AI tools that do not use the OCR progress/cancel controls.
        if (!window.__mikeCallAiModelLockWrapped) {
            window.__mikeCallAiModelLockWrapped = true;
            window.__mikeAiModelRequestCount = 0;
            const _mikeCallAIWithoutModelLock = callAI;
            callAI = async function(...args) {
                window.__mikeAiModelRequestCount = Math.max(0, Number(window.__mikeAiModelRequestCount) || 0) + 1;
                syncTopModelSelectionLocks();
                try {
                    return await _mikeCallAIWithoutModelLock.apply(this, args);
                } finally {
                    window.__mikeAiModelRequestCount = Math.max(0, (Number(window.__mikeAiModelRequestCount) || 1) - 1);
                    syncTopModelSelectionLocks();
                }
            };
        }
;


        // OCR Font Control
        var ocrColumnEnabled = false;
;


        var ocrMultiPageMode = false;
;

        // Ctrl+F / Ctrl+H 快捷键
        document.addEventListener('keydown', function(e) {
            if (!e.ctrlKey && !e.metaKey) return;
            if (e.key === 'f' || e.key === 'F') { e.preventDefault(); ocrShowFindDialog(); }
            else if (e.key === 'h' || e.key === 'H') { e.preventDefault(); ocrShowReplaceDialog(); }
        });
;


        // 查找结果相关变量
        let searchResults = [];
;

        let currentSearchIndex = -1;
;

        let originalContent = null;
;


        // 强制修复Font Awesome图标显示问题
        let fixIconsCallCount = 0;
;

        
        var _themeDropdownCloseTimer = null;
;

        
        // --- File Readers ---
        // 上传按钮下拉菜单控制
        const browseBtn = document.getElementById('browseBtn');
;

        const uploadDropdown = document.getElementById('uploadDropdown');
;

        
        if (browseBtn && uploadDropdown) {
            // 点击按钮直接上传文本
            browseBtn.onclick = function(e) {
                // 如果点击的是下拉箭头，则显示下拉菜单
                if (e.target.closest('.fa-chevron-down')) {
                    e.stopPropagation();
                    uploadDropdown.classList.toggle('hidden');
                } else {
                    // 点击按钮主体，直接上传文本
                    document.getElementById('fileInput').click();
                }
            };
            
            // 点击其他地方关闭下拉菜单
            document.addEventListener('click', function(e) {
                if (!browseBtn.contains(e.target) && !uploadDropdown.contains(e.target)) {
                    uploadDropdown.classList.add('hidden');
                }
            });
        }
;

        
        const fileInput = document.getElementById('fileInput');
;

        if (fileInput) fileInput.onchange = function() { if(this.files[0]) readFile(this.files[0]); this.value = ''; };
;

        const imageFileInput = document.getElementById('imageFileInput');
;

        if (imageFileInput) imageFileInput.onchange = function() { if(this.files[0]) readImageFile(this.files[0]); this.value = ''; };
;


        // 打开上次文档按钮功能
        const openLastBtn = document.getElementById('openLastBtn');
;

        if (openLastBtn) openLastBtn.onclick = () => openLastDocument();
;

        
        let pendingLargeDoc = null;
;


        const clearBtn = document.getElementById('clearBtn');
;

        if (clearBtn) {
        clearBtn.onclick = () => {
            // 确认弹窗
            if (!confirm('确定要清空所有内容吗？此操作不可恢复。')) {
                return;
            }
            
            if (isCompareMode) {
                // 清空版本校勘模式下的A、B区域
                document.getElementById('textA').innerHTML = '';
                document.getElementById('textB').innerHTML = '';
                document.getElementById('fileNameA').innerText = '';
                document.getElementById('fileNameB').innerText = '';
                document.getElementById('hintA').style.display = 'flex';
                document.getElementById('hintB').style.display = 'flex';
            } else {
                // 清空普通模式下的内容
                els.inputText.innerHTML = '';
                els.fileNameDisplay.innerText='未选择文件';
                els.placeholderText.style.display='block';
                els.outputArea.innerHTML='';
                els.stats.classList.add('hidden');
            }
        };
        }
;


        // Tooltips
        document.addEventListener('mouseover', e => { 
            const target = e.target.closest('[data-suggestion]');
            if (target) { 
                const t = document.getElementById('tooltip'); 
                t.textContent = target.getAttribute('data-suggestion'); 
                t.style.display = 'block'; 
                const r = target.getBoundingClientRect(); 
                t.style.left = `${Math.min(r.left, window.innerWidth-320)}px`; 
                t.style.top = `${r.bottom+5}px`; 
            } 
        });
;

        document.addEventListener('mouseout', () => { const t = document.getElementById('tooltip'); if (t) t.style.display = 'none'; });
;

        
        // PDF Worker Init
        window.addEventListener('load', () => {
            if (window.pdfjsLib) {
                var pdfWorkerCdn = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';
                var pdfWorkerLocal = new URL('../assets/libs/pdf.worker.min.js?v=3.11.174-mike-20261119', document.baseURI).href;
                var useLocalWorker = !!window.__mikePdfWorkerLocalAvailable;
                pdfjsLib.GlobalWorkerOptions.workerSrc = window.__pdfWorkerSrc || (useLocalWorker ? pdfWorkerLocal : pdfWorkerCdn);
                window.__pdfWorkerSrc = pdfjsLib.GlobalWorkerOptions.workerSrc;
            }
        });
;


        // --- OCR 测评异体字增补字库：独立待审核分区 ---
        // 点击“标为异体”只写入这里，不直接改写正式 variantMap；但本区会被
        // OCR 测评的关系图读取，因此关系在当前会话和后续刷新后都会生效。
        var _ocrEvalVariantSupplementRecords = [];
;

        var _ocrEvalVariantSupplementLoaded = false;
;

        var _ocrEvalVariantSupplementStaticMap = null;
;

        
        // --- 字表维护功能 ---
        
        // 字表映射对象，用于保存用户自定义字词
        let userDicts = {
            'find-sc': {},
            'find-tc': {},
            'find-variant': {},
            'find-old': {},
            'find-confusion': {},
            'find-sc-error': {},
            'find-word-fail': {},
            'find-taiwan': {}
        };
;

        
        // 用户删减字词备份
        let userRemovedDicts = {
            'find-sc': {},
            'find-tc': {},
            'find-variant': {},
            'find-old': {},
            'find-confusion': {},
            'find-sc-error': {},
            'find-word-fail': {},
            'find-taiwan': {}
        };
;

        
        // 操作历史记录，用于撤销
        let operationHistory = [];
;

        const MAX_OPERATION_HISTORY = 50;
;


        let dictMaintainToastTimer = null;
;

        let dictMaintainToastLastAt = 0;
;

        let dictMaintainSaveLastAt = 0;
;

        let dictMaintainFileHandle = null;
;

        let dictMaintainSaving = false;
;

        
        // 页面加载时恢复用户字表
        window.addEventListener('load', function() {
            const savedUserDicts = sGet('userDicts');
            const savedUserRemovedDicts = sGet('userRemovedDicts');
            
            if (savedUserDicts) {
                try {
                    userDicts = JSON.parse(savedUserDicts);
                } catch (e) {
                    console.error('恢复用户字表失败:', e);
                }
            }
            
            if (savedUserRemovedDicts) {
                try {
                    userRemovedDicts = JSON.parse(savedUserRemovedDicts);
                } catch (e) {
                    console.error('恢复用户删减字表失败:', e);
                }
            }
            
            // 将用户字典合并到全局字表中，确保刷新后用户添加的字词仍然有效
            mergeUserDictsToGlobalMaps();
            initDictMaintainInputs();
        });
;

        
        // 初始化字表维护弹窗的拖动事件
        window.addEventListener('load', function() {
            const header = document.getElementById('dictMaintainModalHeader');
            if (header) {
                header.addEventListener('mousedown', startDragDictMaintain);
            }
        });
;


        // 监听消息点击（多选）
        const chatMsgs = document.getElementById('chatMessages');
;

        if (chatMsgs) {
        chatMsgs.addEventListener('click', (e) => {
            if (!isChatMultiSelect) return;
            const container = e.target.closest('.message-container');
            if (container) {
                container.classList.toggle('selected');
                if (container.classList.contains('selected')) {
                    selectedChatMessages.add(container);
                } else {
                    selectedChatMessages.delete(container);
                }
            }
        });
        }
;


        // 点击外部关闭下拉框
        window.addEventListener('click', (e) => {
            // AI 助手下拉框
            const chatDisplay = document.getElementById('chatModelDisplay');
            const chatOptions = document.getElementById('chatModelOptions');
            if (chatDisplay && chatOptions && !chatDisplay.contains(e.target) && !chatOptions.contains(e.target)) {
                chatOptions.classList.add('hidden');
            }

            // OCR 工具 API 下拉框
            const ocrDisplay = document.getElementById('ocrModelDisplay');
            const ocrOptions = document.getElementById('ocrApiList');
            if (ocrDisplay && ocrOptions && !ocrDisplay.contains(e.target) && !ocrOptions.contains(e.target)) {
                ocrOptions.classList.add('hidden');
            }

            // OCR 工具 AI 引擎下拉框
            const ocrAiDisplay = document.getElementById('ocrAiModelDisplay');
            const ocrAiOptions = document.getElementById('ocrAiModelOptions');
            if (ocrAiDisplay && ocrAiOptions && !ocrAiDisplay.contains(e.target) && !ocrAiOptions.contains(e.target)) {
                ocrAiOptions.classList.add('hidden');
            }

            // 主页 AI 模型下拉框
            const mainDisplay = document.getElementById('mainModelDisplay');
            const mainOptions = document.getElementById('mainModelOptions');
            if (mainDisplay && mainOptions && !mainDisplay.contains(e.target) && !mainOptions.contains(e.target)) {
                mainOptions.classList.add('hidden');
            }
        });
;


        // 在页面加载时初始化粘贴监听
        window.addEventListener('load', () => {
            const chatInput = document.getElementById('chatInput');
            if (chatInput) {
                chatInput.addEventListener('paste', function(e) {
                    const items = (e.clipboardData || e.originalEvent.clipboardData).items;
                    for (let index in items) {
                        const item = items[index];
                        if (item.kind === 'file' && item.type.indexOf('image/') !== -1) {
                            const blob = item.getAsFile();
                            // 尝试获取文件名，如果是剪贴板截图可能没有名字，则生成一个
                            const fileName = blob.name || `剪贴板图片_${new Date().getTime().toString().slice(-6)}.png`;
                            
                            const reader = new FileReader();
                            reader.onload = function(event) {
                                currentLoadedImage = event.target.result;
                                currentLoadedImageMime = item.type;
                                
                                // 显示预览
                                const previewContainer = document.getElementById('chatImagePreviewContainer');
                                const previewImg = document.getElementById('chatImagePreview');
                                if (previewImg) previewImg.src = currentLoadedImage;
                                if (previewContainer) {
                                    previewContainer.style.display = 'flex'; // 使用 flex 以便居中
                                }
                                
                                // 在输入框中显示文件名
                                const currentVal = chatInput.value.trim();
                                const fileTag = `[图片: ${fileName}]`;
                                if (!currentVal.includes(fileTag)) {
                                    chatInput.value = fileTag + (currentVal ? "\n" + currentVal : "");
                                }
                                chatInput.focus();
                            };
                            reader.readAsDataURL(blob);
                        }
                    }
                });
            }
        });
;

        
        // 默认Prompt配置
        const defaultPrompts = {
            glyph: "角色：你是一名精通中国古代文字学、古典文献学、版本学、校勘学、古代文学、历史学的专家。\n检查内容：繁简字误用、一对多关系的简繁字使用不当、使用了异体字、使用了旧字形\n输出格式：原文 → 建议修改\n约束：严禁擅自更换、增减或改写待处理的原文。输出的“原文”部分必须与输入文本在字词上保持 100% 一致。\n" + COMMON_ATTITUDE,
            content: "角色：中国古代文史文献校对专家\n检查内容：讹文、脱文、衍文、倒文、病句、标点符号错误、逻辑矛盾、事实错误、涉及台湾的词汇问题（如国立、国家、中央、某部门、总统等词汇要加引号）\n输出格式：原文 → 建议修改\n约束：严禁擅自更换、增减或改写待处理的原文。输出的“原文”部分必须与输入文本在字词上保持 100% 一致。\n" + COMMON_ATTITUDE,
            custom: "",
            logic: "角色：逻辑学专家\n检查内容：论证逻辑、推理过程、论据与结论、自相矛盾、因果链条、论证层次\n输出格式：原文 → 逻辑分析 → 建议修改\n约束：严禁擅自更换、增减或改写待处理的原文。输出的“原文”部分必须与输入文本在字词上保持 100% 一致。\n" + COMMON_ATTITUDE,
            fact: "角色：中国古代文史考证专家\n检查内容：历史年代、帝王年号与公元对照、人物称谓、地理名称、典章制度、文物文献引用、数字数量\n输出格式：原文 → 考证分析 → 建议修改\n约束：严禁擅自更换、增减或改写待处理的原文。输出的“原文”部分必须与输入文本在字词上保持 100% 一致。\n" + COMMON_ATTITUDE,
            typo: "角色：古籍文字校勘专家\n检查内容：形似字误用、音近字误用、义近字误用、偏旁部首错误、笔画增减错误，脱漏的字词句，多出来的字词句（衍文），颠倒的字词句。\n输出格式：错误 字词句→ 正确字词句 → 理由\n约束：严禁擅自更换、增减或改写待处理的原文。输出的“错误 字词句”部分必须与输入文本在字词上保持 100% 一致。\n" + COMMON_ATTITUDE,
            grammar: "角色：中文语法检查专家\n检查内容：检查论文中的病句，包括：成分残缺或赘余、搭配不当、语序不当、结构混乱、表意不明、不合逻辑\n输出格式：**原文** → **语法分析** → **建议修改**\n约束：严禁擅自更换、增减或改写待处理的原文。输出的\"原文\"部分必须与输入文本在字词上保持 100% 一致，包括繁简字体必须保持一致。如果原文是繁体字，输出也必须使用繁体字；如果原文是简体字，输出也必须使用简体字。\n" + COMMON_ATTITUDE,
            format: "角色：学术论文格式检查专家\n检查内容：检查论文的格式问题，包括：标题层级是否规范、段落缩进是否统一、标点符号使用是否正确、数字和单位的格式、引用格式是否统一\n输出格式：**原文** → **格式分析** → **建议修改**\n约束：严禁擅自更换、增减或改写待处理的原文。输出的\"原文\"部分必须与输入文本在字词上保持 100% 一致，包括繁简字体必须保持一致。如果原文是繁体字，输出也必须使用繁体字；如果原文是简体字，输出也必须使用简体字。遵循学术规范（或为GB/T 7714格式，或为《文学遗产》格式，全文保持一致即可）。\n" + COMMON_ATTITUDE,
            references: "角色：学术论文引文检查专家\n检查内容：检查论文正文中的引文问题，包括：加引号的直接引文、不加引号的间接引文，重点是独立段落引文。检查引用文献内容是否准确、引文与上下文衔接是否合理且流畅、是否存在过度引用、引用不足、过度阐释、错误阐释、有意曲解等问题。独立段落引文还要检查其格式是否规范，例如字体、段前后间距、段左缩进等。检查论文中涉及的古代文献引文的句读（断句）是否正确，包括：句读、标点种类、标点位置、古籍标点规范、标点遗漏或多余，可断可不断的小问题不必指出，重点是检查影响文意理解的\"破句\"问题\n输出格式：**原文** → **引文分析** → **建议修改**\n约束：严禁擅自更换、增减或改写待处理的原文。输出的\"原文\"部分必须与输入文本在字词上保持 100% 一致，包括繁简字体必须保持一致。如果原文是繁体字，输出也必须使用繁体字；如果原文是简体字，输出也必须使用简体字。遵循学术规范（或为GB/T 7714格式，或为《文学遗产》格式，全文保持一致即可）。\n" + COMMON_ATTITUDE,
            polish: "角色：中国古代文史学术写作专家\n检查内容：用词、句式、表达、文风、修辞、术语使用，包括以下几点：\n①古代文史方向的学术论文也属于论文，而非文学作品，要符合古代文史研究学术论文的语言风格，避免使用过多抒情之辞、比喻之辞、极致词汇、宏大叙述、被动句式、复杂句式、“当……”句式、“这是一场……”句式、“如果……那么……”句式，语言风格要朴实、证实，言必有据；\n②不要使用太夸张、浮夸、炫目、华丽的词汇，尽量避免使用过于新颖的、非古代文史专业的、生造的、社会学心理学的理论术语，而要多使用古代文学专业的术语；尽量避免使用影射、投射、折射、场域、符号、王朝、帝国、权力、永恒、建构等词汇。\n③言必有据，不要对文献材料作过度阐释、夸张阐释，避免太过宏大的论述；\n④注意前后段落的衔接、过渡，避免前后语意重复；\n⑤至为重要：引文实事求是，不得虚构文献！不得篡改文献！不得曲解文献！不得乱标引文出处与参考文献！引文尽量使用最新出版的中文文献，要括注引文来源，精确到页码；\n⑥保证全文逻辑统一，不自相矛盾；\n⑦有时需要补充背景史事、理论知识，要添加史料或理论出处，括注史料来源。\n输出格式：原文 → 问题分析 → 润色建议\n约束：严禁擅自更换、增减或改写待处理的原文。输出的“原文”部分必须与输入文本在字词上保持 100% 一致。\n" + COMMON_ATTITUDE,
            trans: "角色：中国古代文史翻译和注释专家\n检查内容：按照信、达、雅的原则逐句翻译成典雅的白话文、疑难字词注释、典故引用说明、文化背景解释、语法结构分析、古今对照\n输出格式：**原文** → **现代翻译** → **注释说明**\n约束：严禁擅自更换、增减或改写待处理的原文。输出的“原文”部分必须与输入文本在字词上保持 100% 一致。\n" + COMMON_ATTITUDE,
                translate: "角色：你是一位专业的中英文翻译专家。\n任务：当整篇文章50%以上内容都是中文时，将所选内容翻译为准确、流畅、地道的英文，保持学术性和专业性；当整篇文章50%以上内容都是英文时，将所选内容翻译为规范、流畅的现代汉语，保持原意的同时提升表达的准确性和可读性。\n输出格式：原文 → 翻译\n约束：保持原意，提升可读性。\n" + COMMON_ATTITUDE,
                toClassical: "角色：你是一位古文专家。\n任务：将所选文字翻译为忠实原文、畅达、典雅、凝练、古朴的文言文，保持原意的同时体现文言文的韵律和美感。\n输出格式：原文 → 文言翻译\n约束：保持原意，体现文言文的典雅和凝练。\n" + COMMON_ATTITUDE
        };
;

        
        // 指令维护弹窗拖动
        let promptMaintainDrag = false;
;

        let promptMaintainX, promptMaintainY;
;

        
        document.addEventListener('mousemove', function(e) {
            if (promptMaintainDrag) {
                e.preventDefault();
                const modalContent = document.getElementById('promptMaintainModalContent');
                modalContent.style.left = (e.clientX - promptMaintainX) + 'px';
                modalContent.style.top = (e.clientY - promptMaintainY) + 'px';
                modalContent.style.transform = 'none';
            }
        });
;

        
        document.addEventListener('mouseup', function() {
            promptMaintainDrag = false;
        });
;

        
        // 初始化指令维护弹窗的拖动事件
        window.addEventListener('load', function() {
            const header = document.getElementById('promptMaintainModalHeader');
            if (header) {
                header.addEventListener('mousedown', startDragPromptMaintain);
            }

            // 指令维护列宽度调整逻辑
            const container = document.getElementById('promptMaintainColumns');
            const resizer1 = document.getElementById('promptResizer1');
            const resizer2 = document.getElementById('promptResizer2');
            const col1 = document.getElementById('promptMaintainCol1');
            const col2 = document.getElementById('promptMaintainCol2');
            const col3 = document.getElementById('promptMaintainCol3');

            if (resizer1 && resizer2) {
                let currentResizer = null;

                const startResize = (e, resizer) => {
                    currentResizer = resizer;
                    resizer.classList.add('dragging');
                    document.addEventListener('mousemove', resize);
                    document.addEventListener('mouseup', stopResize);
                    document.body.style.cursor = 'col-resize';
                    e.preventDefault();
                };

                const resize = (e) => {
                    if (!currentResizer) return;
                    const containerRect = container.getBoundingClientRect();
                    const x = e.clientX - containerRect.left;
                    
                    if (currentResizer === resizer1) {
                        const newCol1Width = (x / containerRect.width) * 100;
                        if (newCol1Width > 10 && newCol1Width < 80) {
                            col1.style.flex = `0 0 ${newCol1Width}%`;
                        }
                    } else if (currentResizer === resizer2) {
                        const col1Rect = col1.getBoundingClientRect();
                        const col1WidthPercent = (col1Rect.width / containerRect.width) * 100;
                        const newCol2Width = ((e.clientX - col1Rect.right) / containerRect.width) * 100;
                        
                        if (newCol2Width > 10 && (col1WidthPercent + newCol2Width) < 90) {
                            col2.style.flex = `0 0 ${newCol2Width}%`;
                        }
                    }
                };

                const stopResize = () => {
                    if (currentResizer) {
                        currentResizer.classList.remove('dragging');
                        currentResizer = null;
                    }
                    document.removeEventListener('mousemove', resize);
                    document.removeEventListener('mouseup', stopResize);
                    document.body.style.cursor = '';
                };

                resizer1.addEventListener('mousedown', (e) => startResize(e, resizer1));
                resizer2.addEventListener('mousedown', (e) => startResize(e, resizer2));
            }
        });
;


        // --- AI批处理工作流功能 ---
        let aiBatchTasks = [];
;

        let aiBatchProcessing = false;
;

        window.__mikeAiBatchProcessing = false;
;

        let aiBatchPaused = false;
;

        let aiBatchCurrentIndex = 0;
;

        
        // 并发控制设置
        let aiBatchConcurrencyPerModel = 2;
;
 // 单个AI并发数（默认2）
        let aiBatchTotalConcurrency = 4;
;


        // 15项AI任务列表（按用户指定顺序）
        const AI_BATCH_TASKS = [
            { id: 'typo', name: '讹脱衍倒' },
            { id: 'punct', name: '句读检查' },
            { id: 'fact', name: '事实查错' },
            { id: 'grammar', name: '检查病句' },
            { id: 'references', name: '引文查证' },
            { id: 'logic', name: '逻辑一致' },
            { id: 'format', name: '格式规范' },
            { id: 'polish', name: '学术润色' },
            { id: 'translate', name: '汉英互译' },
            { id: 'toClassical', name: '译为文言' },
            { id: 'trans', name: '文言译注' },
            { id: 'custom', name: '自定指令' },
            { id: 'deai', name: '查AI特征' },
            { id: 'content', name: 'AI查内容' },
            { id: 'glyph', name: 'AI查字形' }
        ];
;


        // AI批处理UI更新节流
        let aiBatchUIUpdatePending = false;
;

        let aiBatchUIUpdateScheduled = false;
;


        // 点击外部关闭下拉框
        document.addEventListener('click', function(e) {
            if (!e.target.closest('.ai-model-dropdown')) {
                document.querySelectorAll('.ai-model-dropdown-menu').forEach(m => {
                    m.classList.remove('active');
                });
            }
        });
;


        // AI批处理按钮闪烁状态
        let aiBatchBlinkInterval = null;
;


    
;

var _runtimeCurrentText = '';
;

var _runtimeCurrentErrorText = '';
;

var _runtimeLogSelectedType = 'current';
;

var _runtimeLogSelectedId = '';
;

var _runtimeLogSelectedDate = '';
;

var _runtimeLogSelectionRequest = 0;
;

var _runtimeLogCopyFeedbackTimer = null;
;

var _runtimeLogHistory = { previous: null, sessions: [], days: [] };
;

var _aboutFeedbackLastInsertedErrorBlock = '';
;

var _aboutFeedbackLastInsertedErrorStart = -1;
;

if (!window.__mikeRuntimeLogSnapshotTimer) {
    window.__mikeRuntimeLogSnapshotTimer = setInterval(_persistRuntimeLogSnapshotInBackground, 60000);
    setTimeout(_persistRuntimeLogSnapshotInBackground, 15000);
}
;


;

(function startExternalDocumentInbox() {
    var polling = false;
    var inboxUnavailable = false;

    async function openQueuedDocument(ticket, blob) {
        var file = new File([blob], ticket.fileName || 'document', { type: ticket.mimeType || blob.type || 'application/octet-stream' });
        var panel = document.getElementById('ocrToolPanel');
        if (panel && panel.style.display !== 'flex') openOcrTool();
        if (typeof switchOcrMode === 'function') switchOcrMode('mike');
        setReaderRightPaneCollapsed(true);
        processOcrFile(file);
        if (typeof showToast === 'function') showToast('已打开：' + file.name, 'success');
    }

    async function fetchQueuedDocument(ticket) {
        var fileResponse = await fetch('/__mike/open-document/' + encodeURIComponent(ticket.token), { cache: 'no-store' });
        if (!fileResponse.ok) throw new Error('本机文件读取失败（HTTP ' + fileResponse.status + '）');
        return fileResponse.blob();
    }

    async function pollExternalDocument() {
        if (polling || inboxUnavailable) return;
        polling = true;
        var openingDocument = false;
        try {
            var prefetch = window.__mikeExternalDocumentPrefetch;
            if (prefetch) {
                window.__mikeExternalDocumentPrefetch = null;
                var prefetched = await prefetch;
                if (prefetched.kind === 'unavailable') {
                    inboxUnavailable = true;
                    return;
                }
                if (prefetched.kind === 'document') {
                    openingDocument = true;
                    await openQueuedDocument(prefetched.ticket, prefetched.blob);
                    return;
                }
                if (prefetched.kind === 'retry' && prefetched.ticket) {
                    openingDocument = true;
                    var prefetchedBlob = await fetchQueuedDocument(prefetched.ticket);
                    await openQueuedDocument(prefetched.ticket, prefetchedBlob);
                    return;
                }
            }

            var next = await fetch('/__mike/next-document', { cache: 'no-store' });
            if (next.status === 404 || next.status === 405) {
                // Some older/local static servers do not expose the optional
                // document inbox. Stop polling so a missing endpoint cannot
                // flood the browser console with repeated failed requests.
                inboxUnavailable = true;
                return;
            }
            if (next.status !== 204 && !next.ok) {
                throw new Error('本机文档收件箱暂不可用（HTTP ' + next.status + '）');
            }
            if (next.status === 200) {
                var ticket = await next.json();
                openingDocument = true;
                var blob = await fetchQueuedDocument(ticket);
                await openQueuedDocument(ticket, blob);
                openingDocument = false;
            }
        } catch (error) {
            if (openingDocument) {
                console.error('[Reader] external document open failed:', error);
                if (typeof showToast === 'function') showToast('打开文档失败：' + (error.message || error), 'error');
            } else {
                // A stopped local HTTP service cannot recover through repeated
                // polling. Disable this optional channel until the page reloads.
                inboxUnavailable = true;
            }
        } finally {
            polling = false;
            if (!inboxUnavailable) window.setTimeout(pollExternalDocument, 700);
        }
    }
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function() { window.setTimeout(pollExternalDocument, 0); }, { once: true });
    } else {
        window.setTimeout(pollExternalDocument, 0);
    }
})();
;


;

// OCR 结果栏朗读：支持浏览器语音与 Windows 原生 SAPI，不向服务端发送编辑器文本。
(function () {
    'use strict';
    var tts = {
        state: 'idle',
        runId: 0,
        chunks: [],
        chunkIndex: 0,
        textMap: null,
        selectionEditorOffsets: null,
        editorPositionsByOffset: [],
        editorCoordinateByOffset: [],
        readTextSegments: [],
        coordinateData: null,
        readIntervals: new Map(),
        selectionOnly: false,
        rate: 1,
        voiceURI: 'auto',
        nativePollTimer: null,
        nativePollInFlight: false,
        nativePollToken: 0,
        nativeChunkToken: 0,
        voiceOptionsRequest: 0,
        sessionId: String(Math.floor((window.performance && window.performance.timeOrigin || Date.now()) * 1000))
            + '-' + Math.random().toString(36).slice(2)
    };

    function editor() { return document.getElementById('ocrResultEditor'); }
    function speechApi() { return window.speechSynthesis; }
    function safeStorageGet(key, fallback) {
        try { return localStorage.getItem(key) || fallback; } catch (_) { return fallback; }
    }
    function safeStorageSet(key, value) {
        try { localStorage.setItem(key, value); } catch (_) {}
    }
    function toast(message) {
        if (typeof window.showToast === 'function') window.showToast(message);
    }
    function setButtonState(state) {
        tts.state = state;
        var button = document.getElementById('ocrTtsToggleBtn');
        if (!button) return;
        if (state === 'speaking') {
            button.textContent = '暂停';
            button.title = '暂停朗读';
        } else if (state === 'paused') {
            button.textContent = '继续';
            button.title = '继续朗读';
        } else {
            button.textContent = '朗读';
            button.title = '朗读选中文本；未选择时朗读全文（Ctrl+R）';
        }
    }
    function clearSpeechHighlight() {
        try {
            if (window.CSS && CSS.highlights) CSS.highlights.delete('ocr-tts-current');
        } catch (_) {}
    }
    function clearSpeechTextReadHighlight() {
        tts.readTextSegments = [];
        try {
            if (window.CSS && CSS.highlights) CSS.highlights.delete('ocr-tts-read');
        } catch (_) {}
    }
    function clearSpeechCurrentPreviewHighlight() {
        document.querySelectorAll('.ocr-speech-current-box').forEach(function (box) { box.remove(); });
    }
    function clearSpeechPreviewHighlights(clearRead) {
        clearSpeechCurrentPreviewHighlight();
        if (clearRead) {
            document.querySelectorAll('.ocr-speech-read-box').forEach(function (box) { box.remove(); });
            tts.readIntervals.clear();
        }
    }
    function closeTtsMenu() {
        var menu = document.getElementById('ocrTtsMenu');
        var arrow = document.getElementById('ocrTtsMenuToggle');
        if (menu) { menu.style.display = 'none'; menu.classList.add('hidden'); menu.dataset.keepOpen = 'false'; menu.dataset.openedByHover = 'false'; }
        if (arrow) arrow.setAttribute('aria-expanded', 'false');
    }
    function buildTextMap(root) {
        var text = '';
        var positions = [];
        var editorOffset = 0;
        var blockTags = /^(DIV|P|LI|PRE|BLOCKQUOTE|H[1-6])$/;
        function addBreak() {
            if (text && !text.endsWith('\n')) { text += '\n'; positions.push(null); }
        }
        function visit(node) {
            if (node.nodeType === 3) {
                var value = node.nodeValue || '';
                for (var i = 0; i < value.length; i++) {
                    text += value.charAt(i);
                    positions.push({ node: node, offset: i, editorOffset: editorOffset++ });
                }
                return;
            }
            if (node.nodeType !== 1) return;
            var tag = node.tagName;
            if (tag === 'BR') { addBreak(); return; }
            var isBlock = blockTags.test(tag) && node !== root;
            if (isBlock) addBreak();
            for (var child = node.firstChild; child; child = child.nextSibling) visit(child);
            if (isBlock) addBreak();
        }
        for (var child = root.firstChild; child; child = child.nextSibling) visit(child);
        while (text.endsWith('\n')) { text = text.slice(0, -1); positions.pop(); }
        return { text: text, positions: positions };
    }
    var speechCoordinateCharacterPattern = null;
    try { speechCoordinateCharacterPattern = new RegExp('[\\p{L}\\p{N}]', 'u'); } catch (_) {}
    function isSpeechCoordinateCharacter(character) {
        var value = String(character || '');
        return speechCoordinateCharacterPattern
            ? speechCoordinateCharacterPattern.test(value)
            : /[A-Za-z0-9\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]/.test(value);
    }
    function normalizeSpeechCoordinateText(text) {
        var normalized = '';
        var offsets = [];
        text = String(text || '');
        for (var i = 0; i < text.length;) {
            var codePoint = text.codePointAt(i);
            var character = String.fromCodePoint(codePoint);
            if (isSpeechCoordinateCharacter(character)) {
                normalized += character;
                offsets.push(i);
            }
            i += character.length;
        }
        return { text:normalized, offsets:offsets };
    }
    function normalizeTextWithOffsets(text) {
        var normalized = '';
        var offsets = [];
        text = String(text || '');
        for (var i = 0; i < text.length; i++) {
            var ch = text.charAt(i);
            if (/[\s\u200B-\u200D\uFEFF]/.test(ch)) continue;
            normalized += ch;
            offsets.push(i);
        }
        return { text: normalized, offsets: offsets };
    }
    function buildSpeechCoordinateData() {
        var results = [];
        try {
            if (typeof getCurrentPageHighlightResults === 'function') results = getCurrentPageHighlightResults() || [];
        } catch (_) {}
        var entries = [];
        var characters = [];
        var stream = '';
        results.forEach(function (item, itemIndex) {
            item = item || {};
            var text = String(item.text || '');
            var box = item.box || item.location || item.bbox || null;
            if (Array.isArray(box) && box.length >= 4) {
                box = { left:Number(box[0]), top:Number(box[1]), width:Number(box[2])-Number(box[0]), height:Number(box[3])-Number(box[1]) };
            }
            var entry = { item:item, itemIndex:itemIndex, text:text, charCount:text.length, box:box };
            entries.push(entry);
            for (var ci = 0; ci < text.length;) {
                var codePoint = text.codePointAt(ci);
                var ch = String.fromCodePoint(codePoint);
                if (isSpeechCoordinateCharacter(ch)) {
                    stream += ch;
                    characters.push({ itemIndex:itemIndex, charIndex:ci, charCount:ch.length, character:ch });
                }
                ci += ch.length;
            }
        });
        return {
            page:Number(typeof getDisplayedOcrPageNumber === 'function'
                ? getDisplayedOcrPageNumber()
                : ((typeof ocrState !== 'undefined' && (ocrState.renderedPage || ocrState.currentPage)) || 0)),
            entries:entries,
            stream:stream,
            characters:characters,
            searchCursor:0
        };
    }
    function findSpeechChunkCoordinateStart(chunk) {
        if (!tts.coordinateData || !tts.coordinateData.stream || !chunk.normalizedText) return null;
        var data = tts.coordinateData;
        var start = data.stream.indexOf(chunk.normalizedText, data.searchCursor || 0);
        if (start < 0) start = data.stream.indexOf(chunk.normalizedText);
        if (start < 0) return null;
        data.searchCursor = start + chunk.normalizedText.length;
        return start;
    }
    function addSpeechInterval(intervals, start, end) {
        start = Math.max(0, Number(start) || 0);
        end = Math.max(start, Number(end) || 0);
        if (end <= start) return [];
        var old = (intervals || []).slice().sort(function (a,b) { return a.start - b.start; });
        var fresh = [];
        var cursor = start;
        old.forEach(function (range) {
            if (range.end <= cursor || range.start >= end) return;
            if (range.start > cursor) fresh.push({ start:cursor, end:Math.min(range.start, end) });
            cursor = Math.max(cursor, range.end);
        });
        if (cursor < end) fresh.push({ start:cursor, end:end });
        var combined = old.concat([{ start:start, end:end }]).sort(function (a,b) { return a.start - b.start; });
        var merged = [];
        combined.forEach(function (range) {
            var last = merged[merged.length - 1];
            if (last && range.start <= last.end) last.end = Math.max(last.end, range.end);
            else merged.push({ start:range.start, end:range.end });
        });
        intervals.splice(0, intervals.length);
        Array.prototype.push.apply(intervals, merged);
        return fresh;
    }
    function getSpeechCoordinateGroups(chunk, charIndex, charLength) {
        var groups = new Map();
        if (!tts.coordinateData || !tts.coordinateData.entries.length) return groups;
        var start = Math.max(0, Number(charIndex) || 0);
        var end = Math.max(start + 1, start + (Number(charLength) || 1));
        var normalizedOffsets = chunk.normalizedOffsets || [];
        var localIndexes = [];
        for (var ni = 0; ni < normalizedOffsets.length; ni++) {
            if (normalizedOffsets[ni] >= start && normalizedOffsets[ni] < end) localIndexes.push(ni);
        }
        // 当前语音边界落在标点或空白上时，不把它挪到相邻正文字符。
        if (!localIndexes.length) return groups;

        var coordinateStart = chunk.coordinateStart;
        if (coordinateStart !== null && coordinateStart !== undefined) {
            localIndexes.forEach(function (localIndex) {
                var coordinateChar = tts.coordinateData.characters[coordinateStart + localIndex];
                if (!coordinateChar) return;
                var current = groups.get(coordinateChar.itemIndex);
                var coordinateEnd = coordinateChar.charIndex + (coordinateChar.charCount || 1);
                if (!current) current = { start:coordinateChar.charIndex, end:coordinateEnd };
                else { current.start = Math.min(current.start, coordinateChar.charIndex); current.end = Math.max(current.end, coordinateEnd); }
                groups.set(coordinateChar.itemIndex, current);
            });
            if (groups.size) return groups;
        }

        // OCR 文字被用户改动时，仅在编辑器字符流与定位字符流完整一致时回退映射。
        // 该映射忽略标点和空白，因此 AI 标点插入不会导致后续字位移。
        if (!tts.textMap || !tts.editorCoordinateByOffset) return groups;
        localIndexes.forEach(function (localIndex) {
            var ci = normalizedOffsets[localIndex];
            var editorOffset = tts.selectionOnly
                ? (tts.selectionEditorOffsets && tts.selectionEditorOffsets[chunk.start + ci])
                : (tts.textMap.positions[chunk.start + ci] && tts.textMap.positions[chunk.start + ci].editorOffset);
            if (!Number.isFinite(editorOffset)) return;
            var codePoint = chunk.text.codePointAt(ci);
            var spokenChar = String.fromCodePoint(codePoint);
            if (!isSpeechCoordinateCharacter(spokenChar)) return;
            var coordinateChar = tts.editorCoordinateByOffset[editorOffset];
            if (!coordinateChar || coordinateChar.character !== spokenChar) return;
            var range = groups.get(coordinateChar.itemIndex);
            var coordinateEnd = coordinateChar.charIndex + (coordinateChar.charCount || 1);
            if (!range) range = { start:coordinateChar.charIndex, end:coordinateEnd };
            else { range.start = Math.min(range.start, coordinateChar.charIndex); range.end = Math.max(range.end, coordinateEnd); }
            groups.set(coordinateChar.itemIndex, range);
        });
        return groups;
    }
    function buildEditorCoordinateMap() {
        var result = [];
        if (!tts.textMap || !tts.coordinateData) return result;
        var editorCharacters = [];
        for (var i = 0; i < tts.textMap.text.length;) {
            var codePoint = tts.textMap.text.codePointAt(i);
            var character = String.fromCodePoint(codePoint);
            if (isSpeechCoordinateCharacter(character)) {
                var position = tts.textMap.positions[i];
                editorCharacters.push({ character:character, editorOffset:position && position.editorOffset });
            }
            i += character.length;
        }
        var coordinateCharacters = tts.coordinateData.characters || [];
        if (editorCharacters.length !== coordinateCharacters.length) return result;
        for (var ci = 0; ci < editorCharacters.length; ci++) {
            var editorCharacter = editorCharacters[ci];
            var coordinateCharacter = coordinateCharacters[ci];
            if (editorCharacter.character !== coordinateCharacter.character || !Number.isFinite(editorCharacter.editorOffset)) return [];
            result[editorCharacter.editorOffset] = coordinateCharacter;
        }
        return result;
    }
    function getSpeechPreviewOverlay() {
        var imageContainer = document.querySelector('#ocrToolPanel #ocrImageContainer');
        return (imageContainer && imageContainer.querySelector('#ocrHighlightOverlay'))
            || document.getElementById('ocrHighlightOverlay');
    }
    function drawSpeechCoordinateRange(entry, range, className) {
        var overlay = getSpeechPreviewOverlay();
        var box = entry && entry.box;
        if (!overlay || !box || !(Number(box.width) > 0) || !(Number(box.height) > 0)) return null;
        var page = tts.coordinateData && tts.coordinateData.page || Number(ocrState.renderedPage || ocrState.currentPage) || 1;
        var refSize = typeof getPageOcrCoordinateSize === 'function' ? getPageOcrCoordinateSize(page) : null;
        if (!refSize) {
            var image = document.getElementById('ocrMainImage');
            var width = image && (image.naturalWidth || image.width);
            var height = image && (image.naturalHeight || image.height);
            if (width && height) refSize = { w:width, h:height };
        }
        if (!refSize || !refSize.w || !refSize.h) return null;
        var norm = box.normalized && typeof _ocrCoordNormBase === 'function' ? _ocrCoordNormBase(box) : 1;
        var baseW = norm > 1 ? norm : refSize.w;
        var baseH = norm > 1 ? norm : refSize.h;
        var left = Number(box.left) / baseW * 100;
        var top = Number(box.top) / baseH * 100;
        var widthPct = Number(box.width) / baseW * 100;
        var heightPct = Number(box.height) / baseH * 100;
        var charCount = Math.max(1, entry.charCount || 1);
        var from = Math.max(0, Math.min(charCount, range.start));
        var to = Math.max(from, Math.min(charCount, range.end));
        if (charCount > 1 && to > from && to - from < charCount) {
            var ratio = (to - from) / charCount;
            if (Number(box.height) > Number(box.width) * 1.3) {
                top += from / charCount * heightPct;
                heightPct *= ratio;
            } else {
                left += from / charCount * widthPct;
                widthPct *= ratio;
            }
        }
        if (!(widthPct > 0) || !(heightPct > 0)) return null;
        var element = document.createElement('div');
        element.className = className;
        element.dataset.ocrSpeechItem = String(entry.itemIndex);
        element.style.cssText = 'position:absolute;left:' + left + '%;top:' + top + '%;width:' + widthPct + '%;height:' + heightPct + '%;pointer-events:none;box-sizing:border-box;border-radius:2px;';
        if (className === 'ocr-speech-read-box') {
            element.style.background = 'rgba(250,204,21,0.42)';
            element.style.border = '1.5px solid rgba(202,138,4,0.92)';
            element.style.zIndex = '108';
        } else {
            element.style.background = 'rgba(59,130,246,0.42)';
            element.style.border = '2px solid #2563eb';
            element.style.zIndex = '109';
        }
        overlay.appendChild(element);
        return element;
    }
    function updateSpeechPreviewHighlight(chunk, charIndex, charLength) {
        var groups = getSpeechCoordinateGroups(chunk, charIndex, charLength);
        if (!groups.size) { clearSpeechCurrentPreviewHighlight(); return; }
        var overlay = getSpeechPreviewOverlay();
        if (!overlay) return;
        clearSpeechCurrentPreviewHighlight();
        var currentBoxes = [];
        groups.forEach(function (range, itemIndex) {
            var entry = tts.coordinateData.entries[itemIndex];
            if (!entry || !entry.box) return;
            var record = tts.readIntervals.get(itemIndex);
            if (!record) record = { entry:entry, intervals:[] };
            addSpeechInterval(record.intervals, range.start, range.end);
            tts.readIntervals.set(itemIndex, record);
            overlay.querySelectorAll('.ocr-speech-read-box[data-ocr-speech-item="' + itemIndex + '"]').forEach(function (el) { el.remove(); });
            record.intervals.forEach(function (interval) { drawSpeechCoordinateRange(entry, interval, 'ocr-speech-read-box'); });
            var currentBox = drawSpeechCoordinateRange(entry, range, 'ocr-speech-current-box');
            if (currentBox) currentBoxes.push(currentBox);
        });
        var preview = document.getElementById('ocrPreviewArea');
        if (preview && currentBoxes.length) {
            var previewRect = preview.getBoundingClientRect();
            var currentRect = currentBoxes[0].getBoundingClientRect();
            if (currentRect.top < previewRect.top || currentRect.bottom > previewRect.bottom || currentRect.left < previewRect.left || currentRect.right > previewRect.right) {
                currentBoxes[0].scrollIntoView({ behavior:'smooth', block:'center', inline:'nearest' });
            }
        }
    }
    function splitSpeechText(text) {
        var chunks = [];
        var start = 0;
        var limit = 180;
        var breaks = /[。！？；，、,.!?;:\n]/;
        while (start < text.length) {
            var end = Math.min(text.length, start + limit);
            if (end < text.length) {
                var minEnd = start + Math.min(60, end - start);
                for (var i = end - 1; i >= minEnd; i--) {
                    if (breaks.test(text.charAt(i))) { end = i + 1; break; }
                }
            }
            var part = text.slice(start, end);
            if (part.trim()) chunks.push({ text: part, start: start });
            start = end;
        }
        return chunks;
    }
    function getSelectedText(root) {
        var selection = window.getSelection && window.getSelection();
        if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
        var range = selection.getRangeAt(0);
        if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return null;
        var selected = selection.toString().replace(/\u2029/g, '\n');
        return selected.trim() ? selected : null;
    }
    function buildSelectionEditorOffsets(root, selectedText, fullMap, sourceRange) {
        var mapped = new Array(String(selectedText || '').length).fill(null);
        var selection = window.getSelection && window.getSelection();
        if (!fullMap) return mapped;
        var range = sourceRange || (selection && selection.rangeCount ? selection.getRangeAt(0) : null);
        if (!range) return mapped;
        var startOffset = 0;
        try {
            var before = document.createRange();
            before.selectNodeContents(root);
            before.setEnd(range.startContainer, range.startOffset);
            startOffset = before.toString().length;
        } catch (_) {}
        var fullNormalized = normalizeTextWithOffsets(fullMap.text);
        var selectedNormalized = normalizeTextWithOffsets(selectedText);
        if (!selectedNormalized.text) return mapped;
        var startNormalizedIndex = 0;
        while (startNormalizedIndex < fullNormalized.offsets.length) {
            var position = fullMap.positions[fullNormalized.offsets[startNormalizedIndex]];
            if (position && Number(position.editorOffset) >= startOffset) break;
            startNormalizedIndex++;
        }
        var matchStart = fullNormalized.text.indexOf(selectedNormalized.text, startNormalizedIndex);
        if (matchStart < 0) matchStart = fullNormalized.text.indexOf(selectedNormalized.text);
        if (matchStart < 0) return mapped;
        for (var i = 0; i < selectedNormalized.offsets.length; i++) {
            var fullTextIndex = fullNormalized.offsets[matchStart + i];
            var fullPosition = fullMap.positions[fullTextIndex];
            if (fullPosition) mapped[selectedNormalized.offsets[i]] = fullPosition.editorOffset;
        }
        return mapped;
    }
    function speechSegmentsToRanges(segments) {
        var ranges = [];
        (segments || []).forEach(function (segment) {
            if (!segment || !segment.node || segment.end <= segment.start) return;
            try {
                var range = document.createRange();
                range.setStart(segment.node, segment.start);
                range.setEnd(segment.node, segment.end);
                ranges.push(range);
            } catch (_) {}
        });
        return ranges;
    }
    function addSpeechTextPoint(segments, point) {
        if (!point || !point.node) return;
        for (var i = segments.length - 1; i >= 0; i--) {
            var existing = segments[i];
            if (existing.node !== point.node) continue;
            if (point.offset >= existing.start && point.offset < existing.end) return;
            if (point.offset === existing.end) { existing.end++; return; }
        }
        segments.push({ node:point.node, start:point.offset, end:point.offset + 1 });
    }
    function updateSpeechHighlight(chunk, charIndex, length) {
        if (!tts.textMap || !window.Highlight || !window.CSS || !CSS.highlights) return;
        var first = Math.max(0, Number(charIndex) || 0);
        var last = Math.min(chunk.text.length, first + Math.max(1, Number(length) || 1));
        var currentSegments = [];
        for (var i = first; i < last; i++) {
            var editorOffset = tts.selectionOnly
                ? (tts.selectionEditorOffsets && tts.selectionEditorOffsets[chunk.start + i])
                : (tts.textMap.positions[chunk.start + i] && tts.textMap.positions[chunk.start + i].editorOffset);
            if (!Number.isFinite(editorOffset)) continue;
            var point = tts.editorPositionsByOffset[editorOffset];
            if (!point) continue;
            addSpeechTextPoint(tts.readTextSegments, point);
            addSpeechTextPoint(currentSegments, point);
        }
        try {
            var readRanges = speechSegmentsToRanges(tts.readTextSegments);
            if (readRanges.length) {
                var readHighlight = new Highlight(...readRanges);
                readHighlight.priority = 1;
                CSS.highlights.set('ocr-tts-read', readHighlight);
            }
            else CSS.highlights.delete('ocr-tts-read');
            var currentRanges = speechSegmentsToRanges(currentSegments);
            if (currentRanges.length) {
                var currentHighlight = new Highlight(...currentRanges);
                currentHighlight.priority = 2;
                CSS.highlights.set('ocr-tts-current', currentHighlight);
            }
            else CSS.highlights.delete('ocr-tts-current');
        } catch (_) {}
    }
    function selectedVoice() {
        var voices = speechApi() ? speechApi().getVoices() : [];
        if (String(tts.voiceURI || '').indexOf('windows-native:') === 0) return null;
        if (tts.voiceURI && tts.voiceURI !== 'auto') {
            for (var i = 0; i < voices.length; i++) if (voices[i].voiceURI === tts.voiceURI) return voices[i];
        }
        for (var j = 0; j < voices.length; j++) if (/^zh(?:-|_)/i.test(voices[j].lang || '')) return voices[j];
        return null;
    }
    function nativeSpeechApi() {
        return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
    }
    function usesWindowsNativeVoice() {
        return String(tts.voiceURI || '').indexOf('windows-native:') === 0;
    }
    function windowsNativeVoiceName() {
        try { return decodeURIComponent(String(tts.voiceURI).slice('windows-native:'.length)); }
        catch (_) { return String(tts.voiceURI).slice('windows-native:'.length); }
    }
    function nativeRunKey(runId) { return tts.sessionId + ':' + String(runId); }
    function clearNativePoll() {
        tts.nativePollToken++;
        if (tts.nativePollTimer) window.clearTimeout(tts.nativePollTimer);
        tts.nativePollTimer = null;
        tts.nativePollInFlight = false;
    }
    function pollNativeSpeechEvents(runId, chunk, chunkToken) {
        var api = nativeSpeechApi();
        if (!api || typeof api.get_events !== 'function' || runId !== tts.runId || chunkToken !== tts.nativeChunkToken) return;
        if (tts.nativePollInFlight) return;
        tts.nativePollInFlight = true;
        var pollToken = tts.nativePollToken;
        var runKey = nativeRunKey(runId);
        Promise.resolve(api.get_events(runKey)).then(function (events) {
            if (runId !== tts.runId || chunkToken !== tts.nativeChunkToken) return;
            (Array.isArray(events) ? events : []).forEach(function (item) {
                if (chunkToken !== tts.nativeChunkToken || !item || String(item.runId) !== runKey) return;
                if (item.type === 'boundary') {
                    updateSpeechHighlight(chunk, Number(item.charIndex) || 0, Number(item.charLength) || 1);
                    updateSpeechPreviewHighlight(chunk, Number(item.charIndex) || 0, Number(item.charLength) || 1);
                } else if (item.type === 'end') {
                    clearNativePoll();
                    clearSpeechHighlight();
                    clearSpeechCurrentPreviewHighlight();
                    speakNext(runId);
                } else if (item.type === 'error') {
                    clearNativePoll();
                    clearSpeechHighlight();
                    clearSpeechCurrentPreviewHighlight();
                    setButtonState('idle');
                    toast(item.message || 'Windows 原生语音朗读失败');
                }
            });
        }).catch(function (error) {
            if (runId === tts.runId && chunkToken === tts.nativeChunkToken) {
                clearNativePoll();
                clearSpeechHighlight();
                clearSpeechCurrentPreviewHighlight();
                setButtonState('idle');
                toast('Windows 原生语音连接失败：' + (error && error.message ? error.message : error));
            }
        }).finally(function () {
            if (pollToken !== tts.nativePollToken) return;
            tts.nativePollInFlight = false;
            if (runId === tts.runId && chunkToken === tts.nativeChunkToken && tts.state !== 'idle' && !tts.nativePollTimer) {
                tts.nativePollTimer = window.setTimeout(function () {
                    tts.nativePollTimer = null;
                    pollNativeSpeechEvents(runId, chunk, chunkToken);
                }, 80);
            }
        });
    }
    function speakWithWindowsNativeVoice(runId, chunk) {
        var api = nativeSpeechApi();
        if (!api || typeof api.speak !== 'function') {
            setButtonState('idle');
            toast('Windows 原生语音接口尚未就绪，请重新打开软件后再试');
            return;
        }
        clearNativePoll();
        var chunkToken = ++tts.nativeChunkToken;
        Promise.resolve(api.speak(nativeRunKey(runId), chunk.text, windowsNativeVoiceName(), Number(tts.rate) || 1)).then(function (result) {
            if (runId !== tts.runId || chunkToken !== tts.nativeChunkToken) return;
            if (!result || result.ok !== true) {
                setButtonState('idle');
                toast(result && result.error ? result.error : 'Windows 原生语音启动失败');
                return;
            }
            pollNativeSpeechEvents(runId, chunk, chunkToken);
        }).catch(function (error) {
            if (runId !== tts.runId || chunkToken !== tts.nativeChunkToken) return;
            setButtonState('idle');
            toast('Windows 原生语音启动失败：' + (error && error.message ? error.message : error));
        });
    }
    function speakNext(runId) {
        if (runId !== tts.runId || tts.state === 'paused') return;
        if (tts.chunkIndex >= tts.chunks.length) {
            clearNativePoll();
            clearSpeechHighlight();
            clearSpeechCurrentPreviewHighlight();
            setButtonState('idle');
            return;
        }
        var synth = speechApi();
        if (usesWindowsNativeVoice()) {
            var nativeChunk = tts.chunks[tts.chunkIndex++];
            var nativeNormalized = normalizeSpeechCoordinateText(nativeChunk.text);
            nativeChunk.normalizedText = nativeNormalized.text;
            nativeChunk.normalizedOffsets = nativeNormalized.offsets;
            nativeChunk.coordinateStart = findSpeechChunkCoordinateStart(nativeChunk);
            speakWithWindowsNativeVoice(runId, nativeChunk);
            return;
        }
        if (!synth) {
            clearSpeechHighlight();
            clearSpeechCurrentPreviewHighlight();
            setButtonState('idle');
            return;
        }
        var chunk = tts.chunks[tts.chunkIndex++];
        var normalizedChunk = normalizeSpeechCoordinateText(chunk.text);
        chunk.normalizedText = normalizedChunk.text;
        chunk.normalizedOffsets = normalizedChunk.offsets;
        chunk.coordinateStart = findSpeechChunkCoordinateStart(chunk);
        var utterance = new SpeechSynthesisUtterance(chunk.text);
        var voice = selectedVoice();
        if (voice) { utterance.voice = voice; utterance.lang = voice.lang || 'zh-CN'; }
        else utterance.lang = 'zh-CN';
        utterance.rate = Number(tts.rate) || 1;
        utterance.onstart = function () { if (runId === tts.runId) setButtonState('speaking'); };
        utterance.onboundary = function (event) {
            if (runId !== tts.runId) return;
            var charIndex = event.charIndex || 0;
            var charLength = event.charLength || 1;
            updateSpeechHighlight(chunk, charIndex, charLength);
            updateSpeechPreviewHighlight(chunk, charIndex, charLength);
        };
        utterance.onend = function () {
            if (runId !== tts.runId) return;
            clearSpeechHighlight();
            clearSpeechCurrentPreviewHighlight();
            speakNext(runId);
        };
        utterance.onerror = function (event) {
            if (runId !== tts.runId || event.error === 'canceled' || event.error === 'interrupted') return;
            clearSpeechHighlight();
            clearSpeechCurrentPreviewHighlight();
            setButtonState('idle');
            toast('朗读失败：' + (event.error || '系统语音不可用'));
        };
        synth.speak(utterance);
    }
    function beginReading(selectionOverride) {
        var root = editor();
        var synth = speechApi();
        if (!root) return;
        if (usesWindowsNativeVoice()) {
            if (!nativeSpeechApi()) {
                toast('Windows 原生语音接口尚未就绪，请重新打开软件后再试');
                return;
            }
        } else if (!synth || typeof SpeechSynthesisUtterance === 'undefined') {
            toast('当前浏览器不支持系统朗读');
            return;
        }
        var selectedData = selectionOverride || null;
        var selectionText = selectedData && selectedData.text
            ? String(selectedData.text).replace(/\u2029/g, '\n')
            : getSelectedText(root);
        var selectionRange = selectedData && selectedData.range ? selectedData.range : null;
        if (!selectionRange && selectionText) {
            var liveSelection = window.getSelection && window.getSelection();
            if (liveSelection && liveSelection.rangeCount) selectionRange = liveSelection.getRangeAt(0);
        }
        tts.selectionOnly = !!selectionText;
        tts.textMap = buildTextMap(root);
        if (selectionText) {
            tts.selectionEditorOffsets = buildSelectionEditorOffsets(root, selectionText, tts.textMap, selectionRange);
            tts.chunks = splitSpeechText(selectionText);
        } else {
            tts.selectionEditorOffsets = null;
            tts.chunks = splitSpeechText(tts.textMap.text);
        }
        if (!tts.chunks.length) { toast('OCR结果中没有可朗读的文字'); return; }
        clearSpeechPreviewHighlights(true);
        clearSpeechHighlight();
        clearSpeechTextReadHighlight();
        tts.editorPositionsByOffset = [];
        tts.textMap.positions.forEach(function (point) {
            if (point && Number.isFinite(point.editorOffset)) tts.editorPositionsByOffset[point.editorOffset] = point;
        });
        tts.coordinateData = buildSpeechCoordinateData();
        tts.editorCoordinateByOffset = buildEditorCoordinateMap();
        tts.runId++;
        tts.chunkIndex = 0;
        clearNativePoll();
        if (synth) synth.cancel();
        var nativeApi = nativeSpeechApi();
        var runId = tts.runId;
        setButtonState('speaking');
        if (nativeApi && typeof nativeApi.cancel === 'function') {
            // pywebview dispatches API methods on worker threads. Wait for the
            // previous SAPI prompt to cancel before starting the next one.
            Promise.resolve().then(function () { return nativeApi.cancel(nativeRunKey(runId)); }).then(function (result) {
                if (runId !== tts.runId) return;
                if (result && result.ok === false) {
                    if (usesWindowsNativeVoice()) {
                        setButtonState('idle');
                        toast(result.error || '停止上一段 Windows 语音失败');
                        return;
                    }
                    speakNext(runId);
                    return;
                }
                speakNext(runId);
            }).catch(function (error) {
                if (runId !== tts.runId) return;
                if (usesWindowsNativeVoice()) {
                    setButtonState('idle');
                    toast('停止上一段 Windows 语音失败：' + (error && error.message ? error.message : error));
                    return;
                }
                speakNext(runId);
            });
        } else speakNext(runId);
    }

    window.ocrTtsToggle = function (event) {
        if (event) event.stopPropagation();
        var synth = speechApi();
        var useNative = usesWindowsNativeVoice();
        var api = useNative ? nativeSpeechApi() : null;
        if (useNative && !api) { toast('Windows 原生语音接口尚未就绪，请重新打开软件后再试'); return; }
        if (!useNative && !synth) { toast('当前浏览器不支持系统朗读'); return; }
        if (tts.state === 'speaking') {
            if (useNative) {
                Promise.resolve(api.pause()).then(function (result) {
                    if (result && result.ok) setButtonState('paused');
                    else toast(result && result.error ? result.error : '暂停 Windows 语音失败');
                }).catch(function (error) { toast('暂停 Windows 语音失败：' + (error && error.message ? error.message : error)); });
            } else {
                synth.pause();
                setButtonState('paused');
            }
        } else if (tts.state === 'paused') {
            if (useNative) {
                Promise.resolve(api.resume()).then(function (result) {
                    if (result && result.ok) setButtonState('speaking');
                    else toast(result && result.error ? result.error : '继续 Windows 语音失败');
                }).catch(function (error) { toast('继续 Windows 语音失败：' + (error && error.message ? error.message : error)); });
            } else {
                synth.resume();
                setButtonState('speaking');
                var resumeRunId = tts.runId;
                window.setTimeout(function () {
                    if (resumeRunId === tts.runId && tts.state === 'speaking' && !synth.speaking && !synth.pending) speakNext(resumeRunId);
                }, 120);
            }
        } else beginReading();
    };
    window.ocrTtsReadSelection = function (event) {
        if (event) event.stopPropagation();
        var selectionData = typeof getActiveOcrSelection === 'function' ? getActiveOcrSelection() : null;
        if (!selectionData || !String(selectionData.text || '').trim()) {
            toast('请先选择要朗读的文字');
            return;
        }
        var menu = document.getElementById('ocrRightContextMenu');
        if (menu) menu.classList.add('hidden');
        beginReading(selectionData);
    };
    window.ocrTtsStop = function (event) {
        if (event) event.stopPropagation();
        tts.runId++;
        if (speechApi()) speechApi().cancel();
        clearNativePoll();
        var nativeApi = nativeSpeechApi();
        if (nativeApi && typeof nativeApi.cancel === 'function') Promise.resolve(nativeApi.cancel(nativeRunKey(tts.runId))).catch(function () {});
        clearSpeechHighlight();
        clearSpeechTextReadHighlight();
        clearSpeechPreviewHighlights(true);
        tts.coordinateData = null;
        setButtonState('idle');
        closeTtsMenu();
    };
    window.toggleOcrTtsMenu = function (event) {
        if (event) { event.preventDefault(); event.stopPropagation(); }
        var owner = document.getElementById('ocrTtsDropdown');
        var menu = document.getElementById('ocrTtsMenu');
        var arrow = document.getElementById('ocrTtsMenuToggle');
        if (!menu) return;
        var open = menu.style.display === 'block';
        if (open && menu.dataset.openedByHover === 'true') {
            // 悬停箭头已展开时，首次点击将其固定为点击展开，避免点击瞬间反向收起。
            menu.dataset.openedByHover = 'false';
            if (arrow) arrow.setAttribute('aria-expanded', 'true');
            return;
        }
        if (open) {
            closeTtsMenu();
            return;
        }
        if (owner && typeof window.hoverShowDropdown === 'function') window.hoverShowDropdown(owner);
        menu.classList.remove('hidden');
        menu.style.display = 'block';
        menu.dataset.openedByHover = 'false';
        if (arrow) arrow.setAttribute('aria-expanded', 'true');
    };
    window.ocrTtsSetRate = function (value) {
        var rate = Number(value);
        if (!Number.isFinite(rate)) return;
        tts.rate = Math.max(0.5, Math.min(2.5, rate));
        safeStorageSet('ocrTtsRate', String(tts.rate));
    };
    window.ocrTtsSetVoice = function (value) {
        tts.voiceURI = value || 'auto';
        safeStorageSet('ocrTtsVoice', tts.voiceURI);
    };

    function populateVoices() {
        var select = document.getElementById('ocrTtsVoiceSelect');
        var synth = speechApi();
        if (!select) return;
        var requestId = ++tts.voiceOptionsRequest;
        var voices = synth ? (synth.getVoices() || []) : [];
        var chinese = voices.filter(function (voice) { return /^zh(?:-|_)/i.test(voice.lang || '') || /中文|chinese/i.test(voice.name || ''); });
        var choices = chinese.length ? chinese : voices;
        var selected = tts.voiceURI;
        function render(nativeVoices) {
            if (requestId !== tts.voiceOptionsRequest || !document.getElementById('ocrTtsVoiceSelect')) return;
            select.innerHTML = '<option value="auto">默认中文语音</option>';
            if (choices.length) {
                var browserGroup = document.createElement('optgroup');
                browserGroup.label = '浏览器语音';
                choices.forEach(function (voice) {
                    var option = document.createElement('option');
                    option.value = voice.voiceURI;
                    option.textContent = (voice.name || '系统语音') + (voice.lang ? ' (' + voice.lang + ')' : '');
                    browserGroup.appendChild(option);
                });
                select.appendChild(browserGroup);
            }
            if (Array.isArray(nativeVoices) && nativeVoices.length) {
                var nativeGroup = document.createElement('optgroup');
                nativeGroup.label = 'Windows 原生语音';
                nativeVoices.forEach(function (voice) {
                    if (!voice || !voice.name) return;
                    var option = document.createElement('option');
                    option.value = 'windows-native:' + encodeURIComponent(voice.name);
                    option.textContent = voice.name + (voice.culture ? ' (' + voice.culture + ')' : '');
                    nativeGroup.appendChild(option);
                });
                if (nativeGroup.children.length) select.appendChild(nativeGroup);
            }
            if (selected !== 'auto' && Array.from(select.options).some(function (option) { return option.value === selected; })) select.value = selected;
            else select.value = 'auto';
        }
        var api = nativeSpeechApi();
        if (api && typeof api.get_voices === 'function') {
            Promise.resolve(api.get_voices()).then(render).catch(function () { render([]); });
        } else render([]);
    }
    function initializeTts() {
        var rateSelect = document.getElementById('ocrTtsRateSelect');
        var voiceSelect = document.getElementById('ocrTtsVoiceSelect');
        var root = editor();
        tts.rate = Number(safeStorageGet('ocrTtsRate', '1')) || 1;
        tts.voiceURI = safeStorageGet('ocrTtsVoice', 'auto');
        if (rateSelect) {
            var availableRates = Array.from(rateSelect.options).map(function (option) { return Number(option.value); });
            if (!availableRates.some(function (rate) { return rate === tts.rate; })) {
                tts.rate = 1;
                safeStorageSet('ocrTtsRate', '1');
            }
            rateSelect.value = String(tts.rate);
        }
        if (voiceSelect) voiceSelect.value = tts.voiceURI;
        populateVoices();
        if (speechApi()) speechApi().addEventListener && speechApi().addEventListener('voiceschanged', populateVoices);
        window.addEventListener('pywebviewready', populateVoices);
        if (root) {
            root.addEventListener('keydown', function (event) {
                if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'r') {
                    event.preventDefault();
                    window.ocrTtsToggle(event);
                }
            });
            root.addEventListener('input', function () {
                if (tts.state === 'speaking' || tts.state === 'paused') window.ocrTtsStop();
            });
            if (window.MutationObserver) {
                new MutationObserver(function () {
                    if (tts.state === 'speaking' || tts.state === 'paused') window.ocrTtsStop();
                }).observe(root, { subtree: true, childList: true, characterData: true });
            }
        }
        if (document.head && !document.getElementById('ocrTtsHighlightStyle')) {
            var style = document.createElement('style');
            style.id = 'ocrTtsHighlightStyle';
            style.textContent = '::highlight(ocr-tts-read){background:rgba(250,204,21,.38);color:inherit;}::highlight(ocr-tts-current){background:rgba(59,130,246,.45);color:inherit;text-decoration:underline;text-decoration-color:#2563eb;text-decoration-thickness:2px;}';
            document.head.appendChild(style);
        }
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initializeTts, { once: true });
    else initializeTts();
})();
;


