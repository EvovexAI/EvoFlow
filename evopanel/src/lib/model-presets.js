/**
 * 共享模型预设配置
 * models.js 和 assistant.js 共用，只需维护一套数据
 */

// API 接口类型选项
export const API_TYPES = [
  { value: 'openai-completions', label: 'OpenAI 兼容 (最常用)' },
  { value: 'anthropic-messages', label: 'Anthropic 原生' },
  { value: 'openai-responses', label: 'OpenAI Responses' },
  { value: 'google-generative-ai', label: 'Google Gemini' },
]

// 服务商快捷预设（用于添加向导与左侧「厂商」列表）
// 每个厂商支持两种 URL：
// - baseUrl: 普通 API 端点
// - codingBaseUrl: Coding/编程场景专用端点
export const PROVIDER_PRESETS = [
  // 支持 Coding Plan 专属接口的三家排在最前：百炼 → 火山 → 智谱
  { key: 'aliyun', label: '阿里云百炼', baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1', codingBaseUrl: 'https://coding.dashscope.aliyuncs.com/v1', tokenPlanBaseUrl: 'https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1', planModeLabel: 'Token Plan 专属', api: 'openai-completions', site: 'https://www.aliyun.com/product/bailian', desc: 'Token Plan：auto / Qwen / DeepSeek / GLM / 万相（token-plan…/compatible-mode/v1）。Coding Plan：qwen3.7-plus / kimi-k2.5 / glm-5（coding.dashscope…/v1），可与 Token Plan 并存；勿用按量 sk-' },
  { key: 'volcengine', label: '火山引擎', baseUrl: 'https://ark.cn-beijing.volces.com/api/v3', codingBaseUrl: 'https://ark.cn-beijing.volces.com/api/coding/v3', agentPlanBaseUrl: 'https://ark.cn-beijing.volces.com/api/plan/v3', planModeLabel: 'Agent Plan 专属', api: 'openai-completions', site: 'https://www.volcengine.com/product/ark', desc: '方舟 Agent Plan：GLM-5.4 / DeepSeek-V4.1-Flash / Kimi-K3.1-Pro / Doubao-Seed-2.1 / Seedream 5.5 等。Coding Plan 用 /api/coding/v3，可与 Agent Plan 并存；Agent 请用 /api/plan/v3，勿用按量 /api/v3' },
  { key: 'zhipu', label: '智谱 AI', baseUrl: 'https://open.bigmodel.cn/api/paas/v4', codingBaseUrl: 'https://open.bigmodel.cn/api/coding/paas/v4', api: 'openai-completions', site: 'https://www.bigmodel.cn/', desc: '国产大模型领军企业，支持 GLM-5.4 / GLM-5.3 / GLM-5 全系列' },
  { key: 'shengsuanyun', label: '胜算云', baseUrl: 'https://router.shengsuanyun.com/api/v1', codingBaseUrl: 'https://router.shengsuanyun.com/api/v1', api: 'openai-completions', site: 'https://www.shengsuanyun.com/', desc: '国内知名 AI 模型聚合平台，支持多种主流模型' },
  { key: 'siliconflow', label: '硅基流动', baseUrl: 'https://api.siliconflow.cn/v1', codingBaseUrl: 'https://api.siliconflow.cn/v1', api: 'openai-completions', site: 'https://cloud.siliconflow.cn/', desc: '高性价比推理平台，支持 DeepSeek、Qwen 等开源模型' },
  { key: 'minimax', label: 'MiniMax', baseUrl: 'https://api.minimax.chat/v1', codingBaseUrl: 'https://api.minimax.chat/v1', api: 'openai-completions', site: 'https://platform.minimaxi.com/', desc: '国产多模态大模型，支持 MiniMax-Text 系列' },
  { key: 'moonshot', label: '月之暗面 Kimi', baseUrl: 'https://api.moonshot.cn/v1', codingBaseUrl: 'https://api.moonshot.cn/v1', api: 'openai-completions', site: 'https://platform.moonshot.cn', desc: '月之暗面（Moonshot AI）官方 API，支持 Kimi K2.5 / K2.6 / K3 等' },
  {
    key: 'openai',
    label: 'OpenAI / 兼容接口',
    baseUrl: 'https://api.openai.com/v1',
    codingBaseUrl: 'https://api.openai.com/v1',
    api: 'openai-completions',
    site: 'https://platform.openai.com/docs/api-reference',
    desc: 'API Key（按量）走 api.openai.com 或兼容网关；也可在详情页用 ChatGPT/Codex 账号登录，使用订阅额度（无需 API Key）。',
  },
  // Official SDK base has no /v1; ChatAnthropic appends /v1/messages itself.
  { key: 'anthropic', label: 'Anthropic 官方', baseUrl: 'https://api.anthropic.com', codingBaseUrl: 'https://api.anthropic.com', api: 'anthropic-messages' },
  { key: 'deepseek', label: 'DeepSeek', baseUrl: 'https://api.deepseek.com/v1', codingBaseUrl: 'https://api.deepseek.com/v1', api: 'openai-completions' },
  { key: 'google', label: 'Google Gemini', baseUrl: 'https://generativelanguage.googleapis.com/v1beta', codingBaseUrl: 'https://generativelanguage.googleapis.com/v1beta', api: 'google-generative-ai' },
  { key: 'nvidia', label: 'NVIDIA NIM', baseUrl: 'https://integrate.api.nvidia.com/v1', codingBaseUrl: 'https://integrate.api.nvidia.com/v1', api: 'openai-completions', desc: '英伟达推理平台，支持 Llama、Mistral 等模型' },
  {
    key: 'ollama',
    label: 'Ollama (本地)',
    baseUrl: 'http://127.0.0.1:11434/v1',
    codingBaseUrl: 'http://127.0.0.1:11434/v1',
    api: 'openai-completions',
    apiKeyOptional: true,
    site: 'https://ollama.com',
    desc: '本机 Ollama 服务，默认 OpenAI 兼容接口，无需 API Key',
  },
]

/** 模型配置页左侧展示的厂商（与预设一致，用于选栏） */
export const VENDOR_PRESETS = PROVIDER_PRESETS

/** 支持「通用 / Coding Plan / 自定义」接口地址切换的厂商（与面板 UI 一致） */
export const PROVIDER_URL_MODE_KEYS = ['aliyun', 'volcengine', 'zhipu']

// 胜算云推广配置
export const SHENGSUANYUN = {
  baseUrl: 'https://router.shengsuanyun.com/api/v1',
  site: 'https://www.shengsuanyun.com/',
  providerKey: 'shengsuanyun',
  brandName: '胜算云',
  api: 'openai-completions',
}

// 常用模型预设（按服务商分组）
export const MODEL_PRESETS = {
  openai: [
    { id: 'gpt-4o', name: 'GPT-4o', contextWindow: 128000 },
    { id: 'gpt-4o-mini', name: 'GPT-4o Mini', contextWindow: 128000 },
    { id: 'o3-mini', name: 'o3 Mini', contextWindow: 200000, reasoning: true },
    { id: 'gpt-5.4', name: 'GPT-5.4（Codex 订阅）', contextWindow: 272000, reasoning: true, vision: true },
  ],
  anthropic: [
    { id: 'claude-sonnet-4-5-20250514', name: 'Claude Sonnet 4.5', contextWindow: 200000 },
    { id: 'claude-haiku-3-5-20241022', name: 'Claude Haiku 3.5', contextWindow: 200000 },
  ],
  deepseek: [
    {
      id: 'deepseek-flash',
      name: 'DeepSeek V4.1 Flash（多模态）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    { id: 'deepseek-chat', name: 'DeepSeek V3', contextWindow: 64000, section: 'more' },
    { id: 'deepseek-reasoner', name: 'DeepSeek R1', contextWindow: 64000, reasoning: true, section: 'more' },
  ],
  moonshot: [
    {
      id: 'kimi-k2.5',
      name: 'Kimi K2.5（图片理解）',
      contextWindow: 256000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'kimi-k2.6',
      name: 'Kimi K2.6',
      contextWindow: 256000,
      reasoning: true,
      vision: false,
      section: 'recommended',
    },
    {
      id: 'kimi-k3',
      name: 'Kimi K3',
      contextWindow: 256000,
      reasoning: true,
      vision: false,
      section: 'recommended',
    },
  ],
  google: [
    { id: 'gemini-2.5-pro', name: 'Gemini 2.5 Pro', contextWindow: 1000000, reasoning: true },
    { id: 'gemini-2.5-flash', name: 'Gemini 2.5 Flash', contextWindow: 1000000 },
  ],
  ollama: [
    { id: 'qwen2.5:7b', name: 'Qwen 2.5 7B', contextWindow: 32768 },
    { id: 'llama3.2', name: 'Llama 3.2', contextWindow: 8192 },
    { id: 'gemma3', name: 'Gemma 3', contextWindow: 32768 },
  ],
  // 火山方舟 / Agent Plan 快捷添加（对齐套餐概览 2026-12-09）
  volcengine: [
    {
      id: 'ark-code-latest',
      name: 'Auto（ark-code-latest）',
      contextWindow: 256000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'deepseek-v4.1-flash',
      name: 'DeepSeek V4.1 Flash（多模态）',
      contextWindow: 1024000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'kimi-k3.1-pro',
      name: 'Kimi K3.1 Pro',
      contextWindow: 1024000,
      maxOutput: 1024000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'doubao-seed-2.1-lite',
      name: 'Doubao Seed 2.1 Lite',
      contextWindow: 1024000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'minimax-m4',
      name: 'MiniMax M4（多模态）',
      contextWindow: 1049000,
      maxOutput: 256000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'glm-5.4',
      name: 'GLM-5.4（多模态）',
      contextWindow: 1024000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'glm-5.3',
      name: 'GLM-5.3',
      contextWindow: 1024000,
      reasoning: true,
      section: 'recommended',
    },
    {
      id: 'glm-5.3-flash',
      name: 'GLM-5.3 Flash（多模态）',
      contextWindow: 1024000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'deepseek-v4-flash',
      name: 'DeepSeek V4 Flash',
      contextWindow: 1024000,
      reasoning: true,
      section: 'more',
    },
    {
      id: 'deepseek-v4.1-flash-economy',
      name: 'DeepSeek V4.1 Flash Economy',
      contextWindow: 1024000,
      reasoning: true,
      vision: true,
      section: 'more',
    },
    {
      id: 'deepseek-v4-pro',
      name: 'DeepSeek V4 Pro',
      contextWindow: 1024000,
      reasoning: true,
      section: 'more',
    },
    {
      id: 'kimi-k3',
      name: 'Kimi K3',
      contextWindow: 1024000,
      reasoning: true,
      vision: true,
      section: 'more',
    },
    {
      id: 'kimi-k2.8-preview',
      name: 'Kimi K2.8 Preview',
      contextWindow: 1024000,
      maxOutput: 128000,
      reasoning: true,
      vision: true,
      section: 'more',
    },
    {
      id: 'doubao-seed-2.1-pro',
      name: 'Doubao Seed 2.1 Pro',
      contextWindow: 1024000,
      reasoning: true,
      vision: true,
      section: 'more',
    },
    {
      id: 'doubao-seed-evolving',
      name: 'Doubao Seed Evolving',
      contextWindow: 1024000,
      reasoning: true,
      vision: true,
      section: 'more',
    },
    {
      id: 'doubao-seed-2.0-mini',
      name: 'Doubao Seed 2.0 Mini',
      contextWindow: 256000,
      reasoning: true,
      vision: true,
      section: 'more',
    },
  ],
  // 智谱快捷添加：GLM-5.3 系列；section 用于弹窗内「推荐 / 更多」分组
  zhipu: [
    {
      id: 'glm-5.3',
      name: 'GLM-5.3',
      contextWindow: 200000,
      reasoning: true,
      section: 'recommended',
    },
    {
      id: 'glm-5.3-flash',
      name: 'GLM-5.3 Flash',
      contextWindow: 200000,
      reasoning: true,
      section: 'recommended',
    },
  ],
  // 百炼 / Token Plan 快捷添加（对齐个人版套餐概览 2026-12-15）
  aliyun: [
    {
      id: 'auto',
      name: 'Auto',
      contextWindow: 1000000,
      reasoning: true,
      section: 'recommended',
    },
    {
      id: 'qwen4-max',
      name: 'Qwen 4 Max（图片理解）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'qwen3.8-flash',
      name: 'Qwen 3.8 Flash（图片理解）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'qwen3.8-max',
      name: 'Qwen 3.8 Max（图片理解）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'deepseek-v4.1-flash-1214',
      name: 'DeepSeek V4.1 Flash 1214（图片理解）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'deepseek-v4.1-flash',
      name: 'DeepSeek V4.1 Flash（图片理解）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'glm-5.4',
      name: 'GLM 5.4（图片理解）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'recommended',
    },
    {
      id: 'glm-5.3',
      name: 'GLM 5.3',
      contextWindow: 1000000,
      reasoning: true,
      section: 'recommended',
    },
    {
      id: 'qwen3.7-plus',
      name: 'Qwen 3.7 Plus（图片理解）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'more',
    },
    {
      id: 'qwen3.6-flash',
      name: 'Qwen 3.6 Flash（图片理解）',
      contextWindow: 1000000,
      reasoning: true,
      vision: true,
      section: 'more',
    },
    {
      id: 'decision-model',
      name: 'Decision Model（图片理解）',
      contextWindow: 1000000,
      vision: true,
      section: 'more',
    },
  ],
}
