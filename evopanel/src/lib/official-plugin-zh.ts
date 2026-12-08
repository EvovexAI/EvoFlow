/**
 * 官方插件中文展示名 / 描述兜底。
 * marketplace.json 目前无 displayNameI18n / descriptionI18n，
 * 目录与「+」面板在 zh 语言下用此表覆盖英文 slug。
 */
export type OfficialPluginZh = { label: string; description: string }

const OFFICIAL_PLUGIN_ZH: Readonly<Record<string, OfficialPluginZh>> = {
  'browser-use': {
    label: '浏览器操作',
    description: '内置浏览器自动化：打开、导航、点击、输入、截图，并验证网页与本地开发目标。',
  },
  'computer-use': {
    label: '电脑操作',
    description: '桌面应用自动化：鼠标、键盘与界面元素控制。',
  },
  documents: {
    label: '文档',
    description: 'DOCX 文档制作技能。',
  },
  pdf: {
    label: 'PDF',
    description: 'PDF 文档制作技能。',
  },
  presentations: {
    label: '演示文稿',
    description: 'PPTX 演示文稿制作技能。',
  },
  spreadsheets: {
    label: '表格',
    description: 'XLSX 电子表格制作技能。',
  },
  'image-search': {
    label: '图片搜索',
    description: 'EvoFlow 官方图片搜索 MCP，查找配图与参考图。',
  },
  'plugin-creator': {
    label: '插件创建',
    description: '本地开发与校验 EvoFlow 插件：安装、试用与更新。',
  },
  'skill-creator': {
    label: '技能创建',
    description: '创建、编辑并迭代本地 EvoFlow 技能。',
  },
}

function pluginKey(nameOrId: string): string {
  const raw = String(nameOrId || '').trim()
  if (!raw) return ''
  // id 可能是 marketplace/name
  const slash = raw.lastIndexOf('/')
  return (slash >= 0 ? raw.slice(slash + 1) : raw).toLowerCase()
}

export function resolveOfficialPluginZh(
  nameOrId: string,
): OfficialPluginZh | null {
  const key = pluginKey(nameOrId)
  if (!key) return null
  return OFFICIAL_PLUGIN_ZH[key] || null
}

/** zh / zh-CN / zh-Hans 等 */
export function isZhLocale(locale?: string | null): boolean {
  const loc = String(locale || (typeof navigator !== 'undefined' ? navigator.language : 'zh') || 'zh')
    .trim()
    .toLowerCase()
  return loc === 'zh' || loc.startsWith('zh-')
}
