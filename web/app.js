import 'material/app/bar.js'
import 'material/buttons/button.js'
import 'material/buttons/icon-button.js'
import 'material/buttons/fab.js'
import 'material/icon/icon.js'
import 'material/card/card.js'
import 'material/text/text-field.js'
import 'material/select/select.js'
import 'material/select/select-option.js'
import 'material/switch/switch.js'
import 'material/checkbox/checkbox.js'
import 'material/dialog/dialog.js'
import 'material/search/search.js'
import 'material/indicators/progress.js?v=20261127-2'
import 'material/list/list.js'
import 'material/list/list-item.js'
import 'material/internal/ripple/ripple.js'
import { snack as showSnackbar } from 'material/snackbar/snackbar.js'

/* Progress is a shadow-DOM component. Keep these two visual fixes independent
   of cached vendor modules as well: no trailing stop dot, and active bar height
   always equal to the track height. */
function installProgressOverrides() {
  for (const progress of document.querySelectorAll('md-progress')) {
    const shadow = progress.shadowRoot
    if (!shadow || shadow.querySelector('style[data-dsh-progress-fix]')) continue
    const style = document.createElement('style')
    style.dataset.dshProgressFix = ''
    style.textContent = `
      .stop-indicator { display: none !important; }
      .bar { height: var(--_track-height) !important; }
    `
    shadow.append(style)
  }
}

customElements.whenDefined('md-progress').then(() => {
  installProgressOverrides()
  new MutationObserver(installProgressOverrides).observe(document.documentElement, {
    childList: true,
    subtree: true,
  })
})

/* ==================================================================
   RJ 音声库 — 常规收藏查看器
   打开时扫描一次；之后通过「扫描文件夹」手动重新读取。
   ================================================================== */

const $ = (selector, root = document) => root.querySelector(selector)
const collator = new Intl.Collator('ja', { numeric: true, sensitivity: 'base' })

const state = {
  works: [],
  config: {},
  scan: null,
  dataDir: '',
  dataSize: 0,
  loaded: false,
  loadError: '',
  refreshing: false,
  fetchingAll: false,
  fetching: new Set(),
  fetchTotal: 0,
  fetchDone: 0,
  query: '',
  sort: localStorage.getItem('rj-sort') || 'mtime',
  circle: 'all',
  tag: 'all',
  blur: localStorage.getItem('rj-blur') === '1',
  detailRj: null,
  tagsDirty: false,
  files: null,
  player: null,
  volume: 1,
  page: 1,
  pageSize: 24,
  pagination: null,
  stats: null,
  facets: null,
  prefetch: null,
  lastPrefetchRefresh: 0,
  hashBound: false,
  auth: null,
  renderTimer: 0,
  view: location.pathname === '/downloads' ? 'downloads' : location.pathname === '/favorites' ? 'favorites' : 'library',
  downloads: [],
  downloadsActive: 0,
  downloadsBulkAction: '',
  downloadsCoverPending: false,
  downloadsCoverPollCount: 0,
  downloadsTimer: 0,
  downloadsLoading: false,
  downloadsPage: 1,
  downloadsPagination: null,
  downloadsStats: null,
  downloadCompletions: { seen: null, loading: false, timer: 0 },
  favorites: new Set(),
  favoriteWorks: [],
  favoritesLoading: false,
  favoritesPage: 1,
  favoritesPagination: null,
  channelMode: 'both',
  remoteQuerying: false,
  remoteCatalog: null,
  downloadSelection: new Set(),
  downloadWork: null,
  integrity: {
    tasks: [], selectedId: '', renderedId: '', renderedRows: 0, queueMarkup: '',
    initialized: false, loading: false, reload: false, timer: 0, submitting: new Set(),
  },
}

const els = {}

document.addEventListener('DOMContentLoaded', init)

async function init() {
  els.grid = $('#work-grid')
  els.pager = $('#pager')
  els.pagerPrev = $('#pager-prev')
  els.pagerNext = $('#pager-next')
  els.pagerFirst = $('#pager-first')
  els.pagerLast = $('#pager-last')
  els.pagerInput = $('#pager-input')
  els.pagerGo = $('#pager-go')
  els.pagerLabel = $('#pager-label')
  els.empty = $('#empty')
  els.search = $('#search-field')
  els.sort = $('#sort-select')
  els.circle = $('#circle-select')
  els.tag = $('#tag-select')
  els.blur = $('#blur-switch')
  els.scan = $('#scan-btn')
  els.resultLabel = $('#result-label')
  els.cacheLabel = $('#cache-label')
  els.progress = $('#fetch-progress')
  els.progressText = $('#progress-text')
  els.themeIcon = $('#theme-icon')
  els.themeSelect = $('#theme-select')
  els.sleepTimerTrigger = $('#sleep-timer-trigger')
  els.sleepTimerDialog = $('#sleep-timer-dialog')
  els.sleepTimerPicker = $('#sleep-timer-picker')
  els.sleepTimerConfirm = $('#sleep-timer-confirm')
  els.sleepTimerStop = $('#sleep-timer-stop')
  els.detailDialog = $('#detail-dialog')
  els.detailHeadline = $('#detail-headline')
  els.detailContent = $('#detail-content')
  els.detailActions = $('#detail-actions')
  els.integrityPanel = $('#integrity-panel')
  els.integrityTrigger = $('#integrity-trigger')
  els.integrityQueue = $('#integrity-queue')
  els.integrityQueueSummary = $('#integrity-queue-summary')
  els.integrityProgress = $('#integrity-progress')
  els.integrityPanelRepair = $('#integrity-panel-repair')
  els.integrityStatus = $('#integrity-status')
  els.integrityStatusIcon = $('#integrity-status-icon')
  els.integritySummary = $('#integrity-summary')
  els.integrityCurrent = $('#integrity-current')
  els.integrityDetails = $('#integrity-details')
  els.integrityCount = $('#integrity-count')
  els.integrityFiles = $('#integrity-files')
  els.filesDialog = $('#files-dialog')
  els.filesHeadline = $('#files-headline')
  els.filesBack = $('#files-back')
  els.filesBreadcrumb = $('#files-breadcrumb')
  els.filesCount = $('#files-count')
  els.filesList = $('#files-list')
  els.filesEmpty = $('#files-empty')
  els.fileTable = $('.file-table')
  els.playerDialog = $('#player-dialog')
  els.playerHeadline = $('#player-headline')
  els.playerCover = $('#player-cover')
  els.playerCoverWrap = $('#player-cover-wrap')
  els.playerLayout = $('.player-layout')
  els.playerAmbient = $('#player-ambient')
  els.playerEyebrow = $('#player-eyebrow')
  els.playerTrack = $('#player-track')
  els.playerWork = $('#player-work')
  els.playerWorkTrack = $('#player-work-track')
  els.playerSeek = $('#player-seek')
  els.playerProgress = $('#player-progress')
  els.playerTime = $('#player-time')
  els.playerDuration = $('#player-duration')
  els.playerPlay = $('#player-play')
  els.playerPrev = $('#player-prev')
  els.playerNext = $('#player-next')
  els.playerBack5 = $('#player-back5')
  els.playerForward5 = $('#player-forward5')
  els.playerMuteLeft = $('#player-mute-left')
  els.playerMuteRight = $('#player-mute-right')
  els.playerFavorite = $('#player-favorite')
  els.playerClose = $('#player-close-top')
  els.playerWave = $('#player-wave')
  els.miniWaveSvg = $('#mini-wave-svg')
  els.audio = $('#player-audio')
  els.miniPlayer = $('#mini-player')
  els.miniPlayerAnchor = $('#mini-player-anchor')
  els.miniCover = $('#mini-cover')
  els.miniTrack = $('#mini-track')
  els.miniWork = $('#mini-work')
  els.miniFavorite = $('#mini-favorite')
  els.miniPlay = $('#mini-play')
  els.miniWave = $('#mini-wave')
  els.subtitleButtons = [$('#mini-subtitles'), $('#player-subtitles')]
  els.caption = $('#player-caption')
  els.subtitleDialog = $('#subtitle-dialog')
  els.subtitleTrack = $('#subtitle-track')
  els.subtitleStatus = $('#subtitle-status')
  els.settingsDialog = $('#settings-dialog')
  els.scanDir = $('#scan-dir-field')
  els.proxyMode = $('#proxy-mode-select')
  els.proxyUrl = $('#proxy-url-field')
  els.downloadProxyMode = $('#download-proxy-mode-select')
  els.downloadProxyUrl = $('#download-proxy-url-field')
  els.downloadFileConcurrency = $('#download-file-concurrency-field')
  els.downloadConcurrency = $('#download-concurrency-field')
  els.nestedSwitch = $('#nested-switch')
  els.sizesSwitch = $('#sizes-switch')
  els.testResult = $('#test-result')
  els.dataDirEl = $('#data-dir')
  els.dataSizeEl = $('#data-size')
  els.settingsPairing = $('#settings-pairing')
  els.pairingCode = $('#pairing-code')
  els.pairingHint = $('#pairing-hint')
  els.pairingRefresh = $('#pairing-refresh')
  els.settingsDevices = $('#settings-devices')
  els.deviceList = $('#device-list')
  els.deviceCount = $('#device-count')
  els.deviceEmpty = $('#device-empty')
  els.logoutDevice = $('#logout-device')
  els.authGate = $('#auth-gate')
  els.authPin = $('#auth-pin')
  els.authSubmit = $('#auth-submit')
  els.authError = $('#auth-error')
  els.authDeviceName = $('#auth-device-name')
  els.collection = $('#collection')
  els.downloadsPage = $('#downloads-page')
  els.downloadTaskList = $('#download-task-list')
  els.downloadsEmpty = $('#downloads-empty')
  els.downloadsSummary = $('#downloads-summary')
  els.downloadsTotalSpeed = $('#downloads-total-speed')
  els.downloadsSpeedValue = $('#downloads-speed-value')
  els.downloadsResumeAll = $('#downloads-resume-all')
  els.downloadsPauseAll = $('#downloads-pause-all')
  els.downloadsPager = $('#downloads-pager')
  els.downloadsPagerLabel = $('#downloads-pager-label')
  els.downloadsPrev = $('#downloads-prev')
  els.downloadsNext = $('#downloads-next')
  els.favoritesPage = $('#favorites-page')
  els.favoritesList = $('#favorites-list')
  els.favoritesEmpty = $('#favorites-empty')
  els.favoritesSummary = $('#favorites-summary')
  els.favoritesPager = $('#favorites-pager')
  els.favoritesPagerLabel = $('#favorites-pager-label')
  els.favoritesPrev = $('#favorites-prev')
  els.favoritesNext = $('#favorites-next')
  els.downloadRjField = $('#download-rj-field')
  els.downloadRjQuery = $('#download-rj-query')
  els.downloadDialog = $('#download-dialog')
  els.downloadDialogTitle = $('#download-dialog-title')
  els.downloadDialogWorkTitle = $('#download-dialog-work-title')
  els.downloadSelectionCount = $('#download-selection-count')
  els.downloadSelectionSize = $('#download-selection-size')
  els.downloadSelectAll = $('#download-select-all')
  els.downloadExtFilters = $('#download-ext-filters')
  els.downloadFileTree = $('#download-file-tree')
  els.downloadCreate = $('#download-create')

  paintTheme()

  if (!['mtime', 'release', 'title', 'size'].includes(state.sort)) state.sort = 'mtime'
  els.sort.value = state.sort
  els.blur.selected = state.blur
  document.body.classList.toggle('mask-r18', state.blur)

  bindEvents()
  renderSkeletonGrid()
  const auth = await checkAuth()
  state.auth = auth || null
  if (auth && auth.paired === false) {
    showAuthGate(auth)
    return
  }
  await startApp()
}

async function loadConfigState() {
  try {
    const info = await api('/api/config')
    if (info?.config) state.config = { ...state.config, ...info.config }
    if (info?.dataDir) state.dataDir = info.dataDir
    if (typeof info?.dataSize === 'number') state.dataSize = info.dataSize
    return info
  } catch {
    return null
  }
}

async function startApp() {
  if (!els.authGate.hidden) els.authGate.hidden = true
  document.body.classList.remove('auth-locked')
  scheduleDownloadCompletions(0)
  if (!state.visibilityBound) {
    state.visibilityBound = true
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) scheduleDownloadCompletions(0)
    })
  }
  await loadConfigState()
  applyView(false)
  loadIntegrityQueue()
  loadFavorites({ quiet: true })
  if (state.view === 'downloads') await loadDownloads()
  else if (state.view === 'favorites') await loadFavorites()
  else await refresh()
  handleHash()
  if (!state.hashBound) {
    state.hashBound = true
    window.addEventListener('hashchange', handleHash)
  }
  window.addEventListener('popstate', () => {
    state.view = location.pathname === '/downloads' ? 'downloads' : location.pathname === '/favorites' ? 'favorites' : 'library'
    applyView(false)
    if (state.view === 'downloads') loadDownloads()
    else if (state.view === 'favorites') loadFavorites()
    else refresh({ rescan: true })
  })
}

async function checkAuth() {
  try {
    const response = await fetch('/api/auth/status', { cache: 'no-store' })
    if (!response.ok) return null
    return await response.json()
  } catch {
    return null
  }
}

function showAuthGate() {
  const ua = navigator.userAgent
  const name = /iPhone/i.test(ua) ? 'iPhone'
    : /iPad/i.test(ua) ? 'iPad'
    : /Android/i.test(ua) ? 'Android'
    : /Macintosh/i.test(ua) ? 'Mac'
    : /Windows/i.test(ua) ? 'Windows PC'
    : 'This device'
  els.authDeviceName.textContent = name
  els.authError.textContent = ''
  document.body.classList.add('auth-locked')
  els.authGate.hidden = false
  state.downloadCompletions.seen = null
  if (els.filesDialog) els.filesDialog.hidden = true
  if (els.detailDialog) els.detailDialog.hidden = true
  clearTimeout(state.integrity.timer)
  state.integrity.initialized = false
  setIntegrityPanelOpen(false, false)
  requestAnimationFrame(() => els.authPin.focus?.())
}

async function pairDevice() {
  const pin = String(els.authPin.value || '').replace(/\D/g, '')
  if (!/^\d{6}$/.test(pin)) {
    els.authError.textContent = '请输入 6 位数字配对码'
    return
  }
  els.authSubmit.disabled = true
  els.authError.textContent = ''
  try {
    const response = await fetch('/api/auth/pair', {
      method: 'POST',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin, name: els.authDeviceName.textContent }),
    })
    const data = await response.json().catch(() => ({}))
    if (!response.ok) throw new Error(data.error || '配对失败')
    state.auth = { paired: true, local: false, device: data.device || null }
    await startApp()
  } catch (error) {
    els.authError.textContent = error.message
    els.authPin.value = ''
  } finally {
    els.authSubmit.disabled = false
  }
}

/* ------------------------------------------------------------------
   Helpers
   ------------------------------------------------------------------ */

function snack(message, options) {
  const snackbar = showSnackbar(message, options)
  if (typeof snackbar.showPopover === 'function') {
    snackbar.setAttribute('popover', 'manual')
    snackbar.showPopover()
  }
  return snackbar
}

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[ch]))
}

function debounce(fn, wait = 140) {
  let timer = 0
  return (...args) => {
    clearTimeout(timer)
    timer = setTimeout(() => fn(...args), wait)
  }
}

function fmtSize(bytes) {
  if (!bytes || bytes < 0) return '—'
  const gb = bytes / 1073741824
  if (gb >= 1) return `${gb.toFixed(2)} GB`
  const mb = bytes / 1048576
  if (mb >= 1) return `${Math.round(mb)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

function fmtSpeed(bytes) {
  if (!bytes || bytes < 1) return '—'
  return `${fmtSize(bytes)}/s`
}

function durationShort(seconds) {
  if (!seconds) return '—'
  const h = Math.floor(seconds / 3600)
  const m = Math.round((seconds % 3600) / 60)
  return h ? `${h} 小时 ${m} 分` : `${m} 分钟`
}

function releaseShort(value) {
  if (!value) return '—'
  const match = String(value).match(/^(\d{4})-(\d{2})/)
  return match ? `${match[1]}.${match[2]}` : String(value)
}

function releaseFull(value) {
  return value ? String(value).slice(0, 10) : '—'
}

function fmtDate(ts) {
  if (!ts) return '—'
  const date = new Date(ts * 1000)
  if (Number.isNaN(date.getTime())) return '—'
  return `${date.getFullYear()}/${String(date.getMonth() + 1).padStart(2, '0')}/${String(date.getDate()).padStart(2, '0')}`
}

function stripExt(name) {
  return String(name || '').replace(/\.(zip|7z|rar)$/i, '')
}

function shortPath(path) {
  if (!path) return '未设置文件夹'
  const parts = String(path).split(/[\\/]+/).filter(Boolean)
  if (parts.length <= 2) return path
  return `${parts[0]}\\…\\${parts[parts.length - 1]}`
}

function dateValue(work) {
  const value = work.meta?.release
  if (!value) return 0
  const parsed = Date.parse(value)
  return Number.isNaN(parsed) ? 0 : parsed
}

async function api(path, options = {}) {
  const response = await fetch(path, { cache: 'no-store', ...options })
  const text = await response.text()
  let data = {}
  try {
    data = text ? JSON.parse(text) : {}
  } catch {
    throw new Error('本地服务返回了无法解析的内容')
  }
  if (response.status === 401) {
    showAuthGate()
    throw new Error('这台设备需要重新配对')
  }
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`)
  return data
}

/* ------------------------------------------------------------------
   Theme
   ------------------------------------------------------------------ */

const THEMES = {
  light: {
    label: '暖纸浅色',
    color: '#FCF9F2',
    icon: 'dark_mode',
    next: 'dark',
    nextLabel: '切换到夜墨深色主题',
  },
  dark: {
    label: '夜墨深色',
    color: '#0C0C0B',
    icon: 'favorite',
    next: 'pink',
    nextLabel: '切换到少女樱粉主题',
  },
  pink: {
    label: '少女樱粉',
    color: '#FCF6F8',
    icon: 'light_mode',
    next: 'light',
    nextLabel: '切换到暖纸浅色主题',
  },
}

function currentTheme() {
  const value = document.documentElement.dataset.theme
  return Object.hasOwn(THEMES, value) ? value : 'light'
}

function paintTheme() {
  const theme = currentTheme()
  const info = THEMES[theme]
  document.documentElement.dataset.theme = theme
  els.themeIcon.textContent = info.icon
  $('#theme-toggle').setAttribute('aria-label', info.nextLabel)
  if (els.themeSelect && els.themeSelect.value !== theme) {
    els.themeSelect.value = theme
  }
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) meta.setAttribute('content', info.color)
}

function setTheme(next) {
  const theme = Object.hasOwn(THEMES, next) ? next : 'light'
  document.documentElement.dataset.theme = theme
  try {
    localStorage.setItem('rj-theme', theme)
  } catch {
    /* keep going */
  }
  paintTheme()
  if (window.matchMedia('(pointer: coarse)').matches) {
    requestAnimationFrame(() => {
      const y = window.scrollY
      window.scrollTo(0, y + 1)
      window.scrollTo(0, y)
    })
  }
}

/* ------------------------------------------------------------------
   Scan / library
   ------------------------------------------------------------------ */

async function refresh({ rescan = false, announce = false } = {}) {
  if (state.refreshing) return
  state.refreshing = true
  els.scan.disabled = true
  els.scan.classList.add('is-busy')

  try {
    if (rescan) state.page = 1
    const params = new URLSearchParams({
      page: String(state.page),
      page_size: String(state.pageSize),
      sort: state.sort,
    })
    if (rescan) params.set('scan', '1')
    if (state.query.trim()) params.set('q', state.query.trim())
    if (state.circle !== 'all') params.set('circle', state.circle)
    if (state.tag !== 'all') params.set('tag', state.tag)
    const data = await api(`/api/library?${params}`)
    state.dataDir = data.dataDir || state.dataDir
    if (typeof data.dataSize === 'number') state.dataSize = data.dataSize
    state.loadError = ''
    state.loaded = true
    applyLibrary(data)
    if (rescan && announce) {
      snack(`已扫描 · ${data.pagination?.total ?? data.works.length} 个作品`, { duration: 2000 })
    }
  } catch (error) {
    state.loaded = true
    state.loadError = error.message
    snack(`本地服务未连接：${error.message}`, { duration: 3600 })
    render()
  } finally {
    state.refreshing = false
    els.scan.disabled = false
    els.scan.classList.remove('is-busy')
    updateStats()
  }
}

function applyLibrary(data) {
  state.config = data.config || {}
  state.scan = data.scan || null
  state.works = Array.isArray(data.works) ? data.works : []
  state.pagination = data.pagination || null
  state.stats = data.stats || null
  state.facets = data.facets || null
  state.prefetch = data.prefetch || null
  if (state.pagination) state.page = state.pagination.page
  renderCircleOptions()
  renderTagOptions()
  render()
  updateStats()
  renderPrefetch()
  startPrefetchPoll()
}

/* ------------------------------------------------------------------
   Rendering
   ------------------------------------------------------------------ */

function renderSkeletonGrid() {
  els.empty.hidden = true
  els.pager.hidden = true
  els.grid.hidden = false
  els.grid.innerHTML = Array.from({ length: 5 }, () => `
    <md-card type="outlined" class="work-card is-loading" aria-hidden="true">
      <div class="work-media">
        <span class="skeleton" style="position:absolute;inset:0;border-radius:0"></span>
      </div>
      <div class="work-body">
        <span class="skeleton skeleton-title"></span>
        <span class="skeleton skeleton-title short"></span>
        <span class="skeleton skeleton-line"></span>
      </div>
    </md-card>
  `).join('')
}

function render() {
  if (!state.loaded) return

  const total = state.pagination?.total ?? state.works.length
  if (state.loadError && !total) {
    renderEmpty('error')
    return
  }
  if (!total) {
    const filtering = Boolean(state.query.trim()) || state.circle !== 'all' || state.tag !== 'all'
    renderEmpty(filtering ? 'search' : (state.scan?.error ? 'folder-error' : 'folder'))
    return
  }

  els.empty.hidden = true
  els.grid.hidden = false
  els.grid.innerHTML = state.works.map(cardHTML).join('')
  updateStats(total)
  renderPager(total, state.pagination?.pages || 1)
}

function renderPager(total, pages) {
  els.pager.hidden = pages <= 1
  if (pages <= 1) return
  els.pagerLabel.textContent = `第 ${state.page} / ${pages} 页 · ${total} 个作品`
  els.pagerFirst.disabled = state.page <= 1
  els.pagerPrev.disabled = state.page <= 1
  els.pagerNext.disabled = state.page >= pages
  els.pagerLast.disabled = state.page >= pages
  if (!els.pagerInput.matches(':focus-within')) {
    els.pagerInput.value = String(state.page)
  }
}

function cardHTML(work) {
  const meta = work.meta
  const title = meta?.title || stripExt(work.files[0]?.name || work.rj)
  const circle = meta?.circle?.name || ''
  const nsfw = Boolean(meta?.nsfw)
  const ageCategory = String(meta?.age_category || '').toLowerCase()
  const rating = ageCategory.includes('r15') ? 'R15'
    : (ageCategory.includes('r18') || ageCategory.includes('adult') || nsfw) ? 'R18'
    : ''
  const ratingClass = rating ? ` rating-${rating.toLowerCase()}` : ''
  const hasFolder = work.hasFolder || work.files.some((file) => file.kind === 'folder')
  const fileLabel = hasFolder
    ? (work.files.length > 1 ? `${work.files.length} 个文件夹` : 'FOLDER')
    : (work.files.length > 1 ? `${work.files.length} 个压缩包` : 'ZIP')
  const sizeLabel = work.sizeKnown === false ? '—' : fmtSize(work.size)

  const cover = work.cover
    ? `<img class="work-cover" src="${esc(work.cover)}" alt="" loading="lazy" decoding="async" />`
    : ''

  const warning = (work.duplicateCount || 0) > 1
    ? `<div class="work-warning">
         <md-icon>warning</md-icon>
         <span>发现 ${work.duplicateCount} 个同 RJ 条目</span>
       </div>`
    : ''

  let body
  if (meta) {
    body = `
      <h3 class="work-title">${esc(title)}</h3>
      <div class="work-circle"><span>${esc(circle || '未知社团')}</span></div>
      <div class="work-meta">
        <span>${esc(releaseShort(meta.release))}</span>
        <span class="duration">${esc(durationShort(meta.duration))}</span>
        <span class="size">${sizeLabel}</span>
      </div>`
  } else if (work.error) {
    body = `
      <h3 class="work-title">${esc(title)}</h3>
      <div class="work-error">
        <span>${esc(work.error)}</span>
        <button class="retry-link" data-retry="${work.rj}">重试</button>
      </div>
      <div class="work-meta">
        <span>${sizeLabel}</span>
        <span class="size">${fmtDate(work.mtime)}</span>
      </div>`
  } else {
    body = `
      <span class="skeleton skeleton-title"></span>
      <span class="skeleton skeleton-title short"></span>
      <span class="skeleton skeleton-line"></span>
      <div class="work-meta"><span>正在获取资料</span><span class="size">${sizeLabel}</span></div>`
  }

  const cardId = `work-${work.rj}`
  return `<md-card
      id="${cardId}"
      type="outlined"
      class="work-card${nsfw ? ' is-nsfw' : ''}${!meta && !work.error ? ' is-loading' : ''}"
      data-rj="${work.rj}"
      tabindex="0"
      role="button"
      aria-label="${esc(title)}">
    <md-ripple class="card-ripple" for="${cardId}"></md-ripple>
    <div class="work-media">
      <div class="work-placeholder">
        <md-icon>headphones</md-icon>
        <span>${work.rj}</span>
      </div>
      ${cover}
      <div class="work-badges">
        <div class="work-badge-stack">
          <span class="work-rj">${work.rj}</span>
          ${rating ? `<span class="work-rating${ratingClass}">${rating}</span>` : ''}
        </div>
        <div class="work-badge-right">
          <span class="work-count">${fileLabel}</span>
          ${integrityCardBadge(work)}
        </div>
      </div>
    </div>
    <div class="work-body">${warning}${body}</div>
  </md-card>`
}

function updateStats(visibleCount = null) {
  const stats = state.stats || {}
  const total = stats.total ?? state.works.length
  const cached = stats.cached ?? state.works.filter((work) => work.meta).length
  const circles = stats.circles ?? new Set(
    state.works.map((work) => work.meta?.circle?.name).filter(Boolean),
  ).size
  const size = stats.size ?? state.works.reduce((sum, work) => sum + (work.size || 0), 0)

  const visible = visibleCount ?? state.pagination?.total ?? state.works.length
  const sizeText = stats.sizeKnown === undefined || stats.sizeKnown >= total
    ? fmtSize(size)
    : (stats.sizeKnown === 0 ? '—' : `${fmtSize(size)}（部分）`)
  els.resultLabel.textContent = `${visible} 个作品 · ${circles} 个社团 · ${sizeText}`
  els.cacheLabel.textContent = `缓存 ${cached}/${total}`
}

function renderEmpty(kind) {
  els.grid.hidden = true
  els.pager.hidden = true
  els.empty.hidden = false
  const folder = state.config.scan_dir || '尚未设置文件夹'

  if (kind === 'error') {
    els.empty.innerHTML = `
      <div class="empty-icon"><md-icon>cloud_off</md-icon></div>
      <h2>无法连接本地服务</h2>
      <p>${esc(state.loadError || '请确认启动窗口还开着，然后重试。')}</p>
      <div class="empty-actions">
        <md-button color="filled" data-empty="retry" trailing-icon>重新连接<md-icon slot="icon">refresh</md-icon></md-button>
      </div>`
    updateStats(0)
    return
  }

  if (kind === 'search') {
    els.empty.innerHTML = `
      <div class="empty-icon"><md-icon>search_off</md-icon></div>
      <h2>没有匹配的作品</h2>
      <p>换一个关键词，或把社团筛选恢复为「全部社团」。</p>
      <div class="empty-actions">
        <md-button color="filled" data-empty="clear">清除筛选</md-button>
      </div>`
    updateStats(0)
    return
  }

  if (kind === 'folder-error') {
    els.empty.innerHTML = `
      <div class="empty-icon"><md-icon>folder_off</md-icon></div>
      <h2>找不到收藏文件夹</h2>
      <p>${esc(state.scan?.error || '请重新选择一个文件夹。')}</p>
      <p><code>${esc(folder)}</code></p>
      <div class="empty-actions">
        <md-button color="filled" data-empty="settings">更改文件夹</md-button>
        <md-button color="outlined" data-empty="retry">重新扫描</md-button>
      </div>`
    updateStats(0)
    return
  }

  els.empty.innerHTML = `
    <div class="empty-icon"><md-icon>folder_open</md-icon></div>
    <h2>还没有识别到 RJ 文件夹</h2>
    <p>把解压后的 RJ 文件夹放进 <code>${esc(folder)}</code>，点「扫描文件夹」就会自动补全标题、社团和封面。</p>
    <p>只扫描文件夹顶层，不递归找子作品。文件夹名以 RJ 号开头即可，例如 <code>RJ331601</code>；也兼容 zip / 7z / rar。</p>
    <div class="empty-actions">
      <md-button color="filled" data-empty="scan" trailing-icon>扫描文件夹<md-icon slot="icon">refresh</md-icon></md-button>
      <md-button color="outlined" data-empty="settings">更改文件夹</md-button>
    </div>`
  updateStats(0)
}

/* ------------------------------------------------------------------
   Circle filter
   ------------------------------------------------------------------ */

function renderCircleOptions() {
  const counts = new Map(
    (state.facets?.circles || []).map((item) => [item.name, item.count]),
  )
  if (!counts.size) {
    for (const work of state.works) {
      const name = work.meta?.circle?.name
      if (name) counts.set(name, (counts.get(name) || 0) + 1)
    }
  }
  const entries = [...counts.entries()].sort(
    (a, b) => b[1] - a[1] || collator.compare(a[0], b[0]),
  )

  const previous = state.circle
  els.circle.replaceChildren()

  const all = document.createElement('md-select-option')
  all.value = 'all'
  all.displayText = '全部社团'
  all.innerHTML = '<div slot="headline">全部社团</div>'
  els.circle.append(all)

  let selected = all
  for (const [name, count] of entries) {
    const label = `${name} (${count})`
    const option = document.createElement('md-select-option')
    option.value = name
    option.displayText = label
    option.innerHTML = `<div slot="headline">${esc(label)}</div>`
    els.circle.append(option)
    if (name === previous) selected = option
  }

  state.circle = selected === all ? 'all' : previous
  els.circle.selectItem(selected)
}

function renderTagOptions() {
  const counts = new Map(
    (state.facets?.tags || []).map((item) => [item.name, item.count]),
  )
  if (!counts.size) {
    for (const work of state.works) {
      for (const tag of work.meta?.tags || []) {
        counts.set(tag, (counts.get(tag) || 0) + 1)
      }
    }
  }
  const entries = [...counts.entries()].sort(
    (a, b) => b[1] - a[1] || collator.compare(a[0], b[0]),
  )

  const previous = state.tag
  els.tag.replaceChildren()

  const all = document.createElement('md-select-option')
  all.value = 'all'
  all.displayText = '全部标签'
  all.innerHTML = '<div slot="headline">全部标签</div>'
  els.tag.append(all)

  let selected = all
  for (const [name, count] of entries) {
    const label = `${name} (${count})`
    const option = document.createElement('md-select-option')
    option.value = name
    option.displayText = label
    option.innerHTML = `<div slot="headline">${esc(label)}</div>`
    els.tag.append(option)
    if (name === previous) selected = option
  }

  state.tag = selected === all ? 'all' : previous
  els.tag.selectItem(selected)
  state.tagsDirty = false
}

/* ------------------------------------------------------------------
   Metadata fetching
   ------------------------------------------------------------------ */

async function fetchMissing() {
  if (state.fetchingAll) return
  const pending = state.works.filter(
    (work) => work.needsFetch && !work.meta && !state.fetching.has(work.rj),
  )
  if (!pending.length) {
    hideProgress()
    return
  }

  state.fetchingAll = true
  state.fetchTotal = pending.length
  state.fetchDone = 0
  showProgress()

  const queue = pending.map((work) => work.rj)
  const worker = async () => {
    while (queue.length) {
      const rj = queue.shift()
      if (!rj) break
      await fetchOne(rj)
      state.fetchDone += 1
      updateProgress()
    }
  }

  try {
    await Promise.all([worker(), worker(), worker()])
  } finally {
    state.fetchingAll = false
    hideProgress()
    scheduleRender()
    const remaining = state.works.some(
      (work) => work.needsFetch && !work.meta && !state.fetching.has(work.rj),
    )
    if (remaining) setTimeout(fetchMissing, 0)
  }
}

async function fetchOne(rj, force = false) {
  if (state.fetching.has(rj)) return
  state.fetching.add(rj)
  try {
    const result = await api(`/api/work/${rj}${force ? '?force=1' : ''}`)
    const work = state.works.find((item) => item.rj === rj)
    if (!work) return
    if (result.ok && result.work?.meta) {
      Object.assign(work, {
        meta: result.work.meta,
        fetchedAt: result.work.fetchedAt,
        hasCover: result.work.hasCover,
        cover: result.work.cover,
        error: null,
        needsFetch: false,
      })
      state.tagsDirty = true
    } else {
      work.error = result.error || '获取失败'
      work.needsFetch = false
    }
    scheduleRender()
  } catch (error) {
    const work = state.works.find((item) => item.rj === rj)
    if (work) {
      work.error = error.message
      work.needsFetch = false
      scheduleRender()
    }
  } finally {
    state.fetching.delete(rj)
  }
}

function scheduleRender() {
  clearTimeout(state.renderTimer)
  state.renderTimer = setTimeout(() => {
    if (state.tagsDirty) renderTagOptions()
    render()
    updateStats()
  }, 120)
}

let prefetchTimer = 0

function renderPrefetch() {
  const p = state.prefetch
  if (!p || (!p.running && !p.pending)) {
    hideProgress()
    return
  }
  const total = Math.max(1, p.total || p.known || 0)
  els.progress.hidden = false
  els.progress.value = Math.min(1, (p.done || 0) / total)
  els.progressText.textContent = `后台缓存 ${p.done || 0}/${p.total || 0}`
}

function startPrefetchPoll() {
  if (prefetchTimer) return
  const p = state.prefetch
  if (!p || (!p.running && !p.pending)) return
  prefetchTimer = setInterval(async () => {
    try {
      const next = await api('/api/prefetch')
      const before = state.prefetch?.done || 0
      state.prefetch = next
      renderPrefetch()
      if (!next.running && !next.pending) {
        clearInterval(prefetchTimer)
        prefetchTimer = 0
        if (next.done > before && !state.refreshing &&
            !els.settingsDialog.open && els.detailDialog.hidden &&
            document.activeElement !== els.search) {
          refresh()
        }
        return
      }
      if (next.done > before && Date.now() - state.lastPrefetchRefresh > 10000 &&
          !state.refreshing && !els.settingsDialog.open && els.detailDialog.hidden &&
          document.activeElement !== els.search) {
        state.lastPrefetchRefresh = Date.now()
        refresh()
      }
    } catch {
      clearInterval(prefetchTimer)
      prefetchTimer = 0
    }
  }, 3500)
}

function showProgress() {
  els.progress.hidden = false
  updateProgress()
}

function hideProgress() {
  els.progress.hidden = true
  els.progress.value = 0
  els.progressText.textContent = ''
}

function updateProgress() {
  const ratio = state.fetchTotal ? state.fetchDone / state.fetchTotal : 0
  els.progress.value = ratio
  els.progressText.textContent = `${state.fetchDone} / ${state.fetchTotal}`
}

/* ------------------------------------------------------------------
   Detail
   ------------------------------------------------------------------ */

function openDetail(rj) {
  const work = state.works.find((item) => item.rj === rj)
  if (!work) return
  state.detailRj = rj
  const meta = work.meta
  const title = meta?.title || stripExt(work.files[0]?.name || work.rj)
  const circle = meta?.circle?.name || ''
  const tags = (meta?.tags || []).length
    ? `<div class="tag-list">${meta.tags.map((tag) => `<button class="tag" type="button" data-tag="${esc(tag)}">${esc(tag)}</button>`).join('')}</div>`
    : ''

  const localEntries = (work.allFiles && work.allFiles.length) ? work.allFiles : (work.files || [])
  const duplicatePaths = localEntries.length
    ? localEntries.map((file) => file.path || file.name)
    : (work.duplicateNames || [])
  const duplicateWarning = (work.duplicateCount || 0) > 1
    ? `<div class="detail-warning">
         <md-icon>warning</md-icon>
         <div>
           <strong>发现 ${work.duplicateCount} 个同 RJ 本地文件</strong>
           <ul class="detail-warning-paths">${duplicatePaths.map((p) => `<li>${esc(p)}</li>`).join('')}</ul>
         </div>
       </div>`
    : ''

  const facts = meta
    ? `<div class="detail-meta-line">
        <span class="meta-rate">${meta.rate ? `评分 ★ ${Number(meta.rate).toFixed(2)}` : '评分 —'}</span>
        <span>时长 ${esc(durationShort(meta.duration))}</span>
        <span>销量 ${meta.dl_count ? Number(meta.dl_count).toLocaleString('zh-CN') : '—'}</span>
        <span>字幕 ${meta.has_subtitle ? '有' : '无'}</span>
        <span title="${esc((meta.vas || []).join('、'))}">声优 ${esc((meta.vas || []).join('、') || '—')}</span>
      </div>`
    : ''

  const detailFileCount = work.fileCountKnown === false
    ? '—'
    : (work.fileCount || work.files.length)
  const detailSize = work.sizeKnown === false ? '—' : fmtSize(work.size)
  const localPaths = localEntries.length
    ? `<div class="detail-local-paths">
        <div class="detail-local-head">${localEntries.length > 1 ? `本地路径（${localEntries.length} 个）` : '本地路径'}</div>
        ${localEntries.map((file) => {
          const isFolder = file.kind === 'folder'
          const kindLabel = isFolder ? '文件夹' : `压缩包${file.kind ? ` · ${String(file.kind).toUpperCase()}` : ''}`
          const sizeLabel = file.sizeKnown === false ? '未知大小' : fmtSize(file.size)
          const itemPath = file.path || file.name || ''
          return `<div class="detail-local-item">
            <md-icon>${isFolder ? 'folder' : 'archive'}</md-icon>
            <div class="detail-local-main">
              <div class="detail-local-meta">${esc(kindLabel)} · ${esc(sizeLabel)} · ${esc(fmtDate(file.mtime))}</div>
              <code class="detail-local-path">${esc(itemPath)}</code>
            </div>
            <div class="detail-local-actions">
              <md-icon-button data-act="copy-path" data-path="${esc(itemPath)}" aria-label="复制路径">
                <md-icon>content_copy</md-icon>
              </md-icon-button>
              <md-icon-button data-act="reveal-path" data-path="${esc(itemPath)}" aria-label="打开所在位置">
                <md-icon>folder_open</md-icon>
              </md-icon-button>
            </div>
          </div>`
        }).join('')}
      </div>`
    : ''

  const archiveHint = work.hasFolder
    ? ''
    : '<div class="detail-hint">这是压缩包，解压成 RJ 开头的文件夹后，就能直接打开收听。</div>'
  const integrityHint = integrityUnavailable(work)
  const integrityLabel = integrityActionLabel(work.rj)

  const cover = work.cover
    ? `<img src="${esc(work.cover)}" alt="" decoding="async" />`
    : ''

  const ageCategory = String(meta?.age_category || '').toLowerCase()
  const rating = ageCategory.includes('r18') || meta?.nsfw
    ? 'R18'
    : ageCategory.includes('r15')
      ? 'R15'
      : ''
  els.detailHeadline.textContent = `WORK / ${work.rj}`
  const filesBrowser = $('.files-browser')
  if (filesBrowser) $('#files-browser-holder')?.append(filesBrowser)
  els.detailContent.innerHTML = `
    <div class="detail-layout">
      <div>
        <div class="detail-media">
          <div class="work-placeholder"><md-icon>headphones</md-icon><span>${work.rj}</span></div>
          ${cover}
        </div>
      </div>
      <div class="detail-info">
        <div class="detail-release">
          <span class="rj">${work.rj}</span>
          ${meta?.release ? `<span>${esc(releaseFull(meta.release))}</span>` : ''}
          ${rating ? `<span class="work-rating rating-${rating.toLowerCase()}">${rating}</span>` : ''}
        </div>
        <h2 class="detail-title">${esc(title)}</h2>
        <div class="detail-circle">${esc(circle || (meta ? '未知社团' : '等待获取社团信息'))}</div>
        ${facts}
        ${tags}
        <div class="detail-inline-actions">
          ${meta
            ? `<md-button color="filled" href="https://asmr.one/work/${work.rj}" target="_blank" rel="noopener"><md-icon slot="icon">open_in_new</md-icon>asmr.one</md-button>`
            : `<md-button color="filled" data-act="fetch"><md-icon slot="icon">download</md-icon>获取资料</md-button>`}
          <md-button color="tonal" data-act="cloud-integrity"${integrityHint ? ' disabled aria-describedby="integrity-hint"' : ''}><md-icon slot="icon">fact_check</md-icon><span>${integrityLabel}</span></md-button>
          <md-button color="text" data-act="copy"><md-icon slot="icon">content_copy</md-icon>复制 RJ</md-button>
        </div>
        ${integrityHint ? `<div class="detail-integrity-hint" id="integrity-hint">${esc(integrityHint)}</div>` : ''}
        <div class="detail-file-stats">${detailFileCount} 个文件 · ${detailSize}</div>
        ${localPaths}
        <div class="detail-files-mount" id="detail-files-mount"></div>
        ${duplicateWarning}
        ${work.error ? `<div class="detail-error">${esc(work.error)}</div>` : ''}
        ${integrityHistorySection(work)}
      </div>
    </div>`

  const filesMount = $('#detail-files-mount')
  const mountedBrowser = $('.files-browser')
  if (filesMount && mountedBrowser) {
    filesMount.append(mountedBrowser)
    mountedBrowser.hidden = !work.hasFolder
    if (work.hasFolder) {
      loadFiles(rj)
    } else {
      filesMount.insertAdjacentHTML('afterbegin', archiveHint)
    }
  }

  els.detailActions.innerHTML = ''

  if (els.detailDialog.hidden) els.detailDialog.hidden = false
}

async function refreshDetail(rj) {
  const work = state.works.find((item) => item.rj === rj)
  if (!work) return
  await fetchOne(rj, true)
  openDetail(rj)
  const latest = state.works.find((item) => item.rj === rj)
  snack(latest?.meta ? '资料已更新' : (latest?.error || '获取失败'), { duration: 2200 })
}

/* ------------------------------------------------------------------
   File browser
   ------------------------------------------------------------------ */

function openFiles(rj, path = '') {
  const work = state.works.find((item) => item.rj === rj)
  if (!work) return
  if (!work.hasFolder) {
    snack('这个作品只有压缩包，解压成 RJ 文件夹后才能浏览文件', { duration: 2800 })
    return
  }
  if (els.detailDialog.hidden || state.detailRj !== rj) {
    openDetail(rj)
    if (path) loadFiles(rj, path)
  } else {
    loadFiles(rj, path)
  }
  requestAnimationFrame(() => {
    $('#detail-files-mount')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  })
}

async function loadFiles(rj, path = '') {
  if (els.filesHeadline) els.filesHeadline.textContent = `FILES / ${rj}`
  try {
    const data = await api(`/api/files?rj=${encodeURIComponent(rj)}&path=${encodeURIComponent(path)}`)
    if (!data.ok) {
      snack(data.error || '读取文件夹失败', { duration: 2600 })
      return
    }
    state.files = data
    renderFiles()
  } catch (error) {
    snack(error.message, { duration: 2600 })
  }
}

function renderFiles() {
  const data = state.files
  if (!data) return
  const entries = data.entries || []
  const audioCount = entries.filter((entry) => entry.kind === 'audio').length

  els.filesBack.disabled = !data.path
  els.filesCount.textContent = `${audioCount} 音频 / ${entries.length} 项`
  els.filesEmpty.hidden = entries.length > 0
  els.fileTable.hidden = entries.length === 0

  const parts = data.path ? data.path.split('/') : []
  let accumulated = ''
  const crumbs = [`<button class="crumb" data-path="">${esc(data.base)}</button>`]
  for (const part of parts) {
    accumulated = accumulated ? `${accumulated}/${part}` : part
    crumbs.push('<md-icon>chevron_right</md-icon>')
    crumbs.push(`<button class="crumb" data-path="${esc(accumulated)}">${esc(part)}</button>`)
  }
  els.filesBreadcrumb.innerHTML = crumbs.join('')

  if (!entries.length) {
    els.filesEmpty.innerHTML = `
      <div class="empty-icon"><md-icon>folder_open</md-icon></div>
      <h2>空文件夹</h2>
      <p>这里没有可显示的文件。</p>`
    return
  }

  const currentRj = data.rj || state.detailRj || ''
  els.filesList.innerHTML = entries.map((entry) => {
    const icon = entry.kind === 'folder'
      ? 'folder'
      : entry.kind === 'audio'
        ? 'audio_file'
        : fileIcon(entry.ext)
    const duration = entry.kind === 'audio' ? '--:--' : '—'
    const durationAttr = entry.kind === 'audio'
      ? ` data-duration-path="${esc(entry.path)}"`
      : ''
    const favorited = entry.kind === 'audio' && isTrackFavorited(currentRj, entry.path)
    const favAction = entry.kind === 'audio'
      ? `<md-icon-button
          class="fav-btn file-fav${favorited ? ' is-favorited' : ''}"
          data-fav-rj="${esc(currentRj)}"
          data-fav-path="${esc(entry.path)}"
          data-fav-name="${esc(entry.name)}"
          aria-label="${favorited ? '取消收藏音频' : '收藏音频'}"
          aria-pressed="${favorited ? 'true' : 'false'}">
          <md-icon>star</md-icon>
        </md-icon-button>`
      : '<span class="file-fav-spacer" aria-hidden="true"></span>'
    const tag = entry.previewUrl ? 'a' : 'div'
    const action = entry.previewUrl
      ? `href="${esc(entry.previewUrl)}" target="_blank" rel="noopener noreferrer"`
      : 'role="button" tabindex="0"'
    return `<${tag} class="file-row" ${action} data-kind="${entry.kind}" data-path="${esc(entry.path)}" title="${esc(entry.name)}">
      <md-ripple></md-ripple>
      <span class="file-name"><md-icon class="file-icon">${icon}</md-icon><span>${esc(entry.name)}</span></span>
      <span class="file-size"${durationAttr}>${duration}</span>
      <span class="file-date">${fmtDate(entry.mtime)}</span>
      ${favAction}
    </${tag}>`
  }).join('')
  loadFileDurations(currentRj, entries)
  markPlayingFile()
  syncFavoriteButtons()
}

let fileDurationToken = 0

async function loadFileDurations(rj, entries) {
  const token = ++fileDurationToken
  const spans = [...els.filesList.querySelectorAll('.file-size[data-duration-path]')]
  if (!spans.length) return
  const byPath = new Map(spans.map((span) => [span.dataset.durationPath, span]))
  for (const entry of entries) {
    if (token !== fileDurationToken) return
    if (entry.kind !== 'audio') continue
    const span = byPath.get(entry.path)
    if (!span) continue
    const source = entry.url
      || `/api/stream?rj=${encodeURIComponent(rj)}&path=${encodeURIComponent(entry.path)}`
    span.textContent = await readAudioDuration(source)
  }
}

function readAudioDuration(source) {
  return new Promise((resolve) => {
    const audio = new Audio()
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      audio.removeAttribute('src')
      audio.load()
      resolve(value)
    }
    const timer = setTimeout(() => finish('—'), 8000)
    audio.preload = 'metadata'
    audio.onloadedmetadata = () => {
      finish(Number.isFinite(audio.duration) && audio.duration > 0
        ? formatTime(audio.duration)
        : '—')
    }
    audio.onerror = () => finish('—')
    audio.src = source
  })
}

function markPlayingFile() {
  const rows = els.filesList?.querySelectorAll('.file-row') || []
  const player = state.player
  const track = player?.tracks[player.index]
  const data = state.files
  const activePath = player && track && data && data.rj === player.work.rj
    ? track.path
    : ''
  for (const row of rows) {
    const isPlaying = Boolean(activePath)
      && row.dataset.kind === 'audio'
      && row.dataset.path === activePath
    row.classList.toggle('is-playing', isPlaying)
    if (isPlaying) row.setAttribute('aria-current', 'true')
    else row.removeAttribute('aria-current')
  }
}

function fileIcon(ext) {
  if (['jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'].includes(ext)) return 'image'
  if (['txt', 'md', 'log', 'nfo'].includes(ext)) return 'description'
  if (['zip', '7z', 'rar'].includes(ext)) return 'folder_zip'
  if (['mp4', 'mkv', 'webm', 'avi'].includes(ext)) return 'movie'
  if (ext === 'pdf') return 'picture_as_pdf'
  return 'draft'
}

/* ------------------------------------------------------------------
   Player
   ------------------------------------------------------------------ */

const playerColorCache = new Map()
let wavePhase = 0
let waveRaf = 0
let waveLastTs = 0

function buildWave(progress, phase, pixelWidth) {
  const width = 600
  const height = 14
  const start = 2
  const unit = width / Math.max(1, pixelWidth)
  const wavelength = 24 * unit
  const ratio = Math.max(0, Math.min(1, progress))
  const end = start + ratio * (width - 4)
  const center = height / 2
  const amplitude = 5
  const waveY = (x) => center + Math.sin(
    (x - start) / wavelength * Math.PI * 2 + phase - Math.PI / 2,
  ) * amplitude
  let active = ''
  if (end > start + 0.5) {
    active = `M ${start} ${waveY(start).toFixed(2)}`
    for (let x = start + 3; x <= end; x += 3) {
      active += ` L ${x.toFixed(1)} ${waveY(x).toFixed(2)}`
    }
    active += ` L ${end.toFixed(1)} ${waveY(end).toFixed(2)}`
  }
  const lineStart = ratio <= 0 ? start : Math.min(598, end + 10 * unit)
  const track = lineStart < 598 ? `M ${lineStart.toFixed(1)} 7 L 598 7` : ''
  return { active, track }
}

function renderWave() {
  if (!els.playerWave || !els.miniWaveSvg) return
  const duration = els.audio.duration
  const ratio = Number.isFinite(duration) && duration > 0
    ? Math.max(0, Math.min(1, els.audio.currentTime / duration))
    : 0
  for (const svg of [els.playerWave, els.miniWaveSvg]) {
    const pixelWidth = svg.getBoundingClientRect().width || 600
    const wave = buildWave(ratio, wavePhase, pixelWidth)
    svg.querySelector('.wave-active')?.setAttribute('d', wave.active)
    svg.querySelector('.wave-track')?.setAttribute('d', wave.track)
  }
}

function startWaveAnimation() {
  if (waveRaf || !state.player) return
  waveLastTs = performance.now()
  const tick = (ts) => {
    if (!state.player || els.audio.paused) {
      waveRaf = 0
      return
    }
    wavePhase += (ts - waveLastTs) / 1000 * 1.8
    waveLastTs = ts
    renderWave()
    waveRaf = requestAnimationFrame(tick)
  }
  waveRaf = requestAnimationFrame(tick)
}

function rgbToHsl(r, g, b) {
  r /= 255
  g /= 255
  b /= 255
  const max = Math.max(r, g, b)
  const min = Math.min(r, g, b)
  const l = (max + min) / 2
  if (max === min) return { h: 0, s: 0, l }
  const d = max - min
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
  let h
  if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6
  else if (max === g) h = ((b - r) / d + 2) / 6
  else h = ((r - g) / d + 4) / 6
  return { h: h * 360, s, l }
}

function hslCss(h, s, l) {
  return `hsl(${Math.round(h)} ${Math.round(s * 100)}% ${Math.round(l * 100)}%)`
}

function setPlayerWork(text) {
  const value = String(text || '')
  if (!els.playerWorkTrack) return
  els.playerWorkTrack.replaceChildren()
  for (let i = 0; i < 2; i += 1) {
    const item = document.createElement('span')
    item.className = 'player-work-item'
    item.textContent = value
    els.playerWorkTrack.append(item)
  }
  els.playerWork.setAttribute('aria-label', value)
  requestAnimationFrame(updatePlayerWorkMarquee)
}

function updatePlayerWorkMarquee() {
  if (!els.playerWork || !els.playerWorkTrack) return
  const item = els.playerWorkTrack.querySelector('.player-work-item')
  if (!item) return
  els.playerWork.classList.remove('is-overflow')
  els.playerWorkTrack.style.animation = 'none'
  const style = getComputedStyle(els.playerWork)
  const contentWidth = els.playerWork.clientWidth
    - (parseFloat(style.paddingLeft) || 0)
    - (parseFloat(style.paddingRight) || 0)
  const itemWidth = item.getBoundingClientRect().width
  if (itemWidth > contentWidth + 1) {
    els.playerWork.classList.add('is-overflow')
    const duration = Math.max(6, Math.min(24, itemWidth / 35))
    els.playerWorkTrack.style.setProperty('--marquee-duration', `${duration.toFixed(1)}s`)
    void els.playerWorkTrack.offsetWidth
    els.playerWorkTrack.style.animation = ''
  }
}

function applyPlayerColor(work) {
  if (!work?.cover) {
    els.playerDialog.style.removeProperty('--player-bg')
    els.playerDialog.style.removeProperty('--player-accent')
    els.playerDialog.style.removeProperty('--player-fg')
    els.playerDialog.style.removeProperty('--player-play-bg')
    els.playerDialog.style.removeProperty('--player-play-fg')
    return
  }
  const cached = playerColorCache.get(work.cover)
  if (cached) {
    setPlayerColor(cached)
    return
  }
  const img = new Image()
  img.crossOrigin = 'anonymous'
  img.onload = () => {
    try {
      const size = 32
      const canvas = document.createElement('canvas')
      canvas.width = size
      canvas.height = size
      const ctx = canvas.getContext('2d', { willReadFrequently: true })
      ctx.drawImage(img, 0, 0, size, size)
      const pixels = ctx.getImageData(0, 0, size, size).data
      const buckets = Array.from({ length: 12 }, () => ({ weight: 0, r: 0, g: 0, b: 0 }))
      let fallback = { weight: 0, r: 0, g: 0, b: 0 }
      for (let i = 0; i < pixels.length; i += 4) {
        if (pixels[i + 3] < 160) continue
        const pr = pixels[i]
        const pg = pixels[i + 1]
        const pb = pixels[i + 2]
        const max = Math.max(pr, pg, pb)
        const min = Math.min(pr, pg, pb)
        const hsl = rgbToHsl(pr, pg, pb)
        if (hsl.l < 0.08 || hsl.l > 0.92) continue
        const weight = 0.2 + hsl.s * 1.8
        fallback.weight += weight
        fallback.r += pr * weight
        fallback.g += pg * weight
        fallback.b += pb * weight
        if (hsl.s < 0.12) continue
        const bucket = buckets[Math.min(11, Math.floor(hsl.h / 30))]
        bucket.weight += weight
        bucket.r += pr * weight
        bucket.g += pg * weight
        bucket.b += pb * weight
      }
      const dominant = buckets.reduce((best, bucket) => (
        bucket.weight > best.weight ? bucket : best
      ), { weight: 0, r: 0, g: 0, b: 0 })
      const source = dominant.weight > 0 ? dominant : fallback
      if (!source.weight) throw new Error('no pixels')
      const r = source.r / source.weight
      const g = source.g / source.weight
      const b = source.b / source.weight
      const hsl = rgbToHsl(r, g, b)
      const hue = hsl.s < 0.08 ? 28 : hsl.h
      const saturation = Math.max(0.32, Math.min(0.58, hsl.s))
      const color = {
        bg: hslCss(hue, Math.min(0.34, saturation * 0.7), 0.12),
        accent: hslCss(hue, saturation, 0.76),
        playBg: hslCss(hue, saturation, 0.82),
        playFg: hslCss(hue, saturation, 0.16),
      }
      playerColorCache.set(work.cover, color)
      setPlayerColor(color)
    } catch {
      /* keep the default surface */
    }
  }
  img.src = work.cover
}

function setPlayerColor(color) {
  els.playerDialog.style.setProperty('--player-bg', color.bg)
  els.playerDialog.style.setProperty('--player-accent', color.accent)
  els.playerDialog.style.setProperty('--player-fg', '#fff')
  if (color.playBg) els.playerDialog.style.setProperty('--player-play-bg', color.playBg)
  if (color.playFg) els.playerDialog.style.setProperty('--player-play-fg', color.playFg)
}

function openPlayer(work, track, tracks) {
  if (!work || !track) return
  const index = Math.max(0, tracks.findIndex((item) => item.path === track.path))
  state.player = { work, tracks, index }
  els.playerHeadline.textContent = `NOW PLAYING / ${work.rj}`
  els.playerCover.hidden = !work.cover
  els.playerCover.src = work.cover || ''
  els.playerAmbient.style.backgroundImage = work.cover ? `url("${work.cover}")` : ''
  applyPlayerColor(work)
  els.playerEyebrow.textContent = `${work.meta?.circle?.name || 'UNKNOWN CIRCLE'} · ${index + 1} / ${tracks.length}`
  els.playerTrack.textContent = track.name
  setPlayerWork(work.meta?.title || work.rj)
  playCurrent()
}

let audioChannelGraph = null

function ensureAudioChannelGraph() {
  if (audioChannelGraph) return audioChannelGraph
  const AudioCtx = window.AudioContext || window.webkitAudioContext
  if (!AudioCtx) return null
  const ctx = new AudioCtx()
  const source = ctx.createMediaElementSource(els.audio)
  const stereo = ctx.createGain()
  stereo.channelCount = 2
  stereo.channelCountMode = 'explicit'
  stereo.channelInterpretation = 'speakers'
  const splitter = ctx.createChannelSplitter(2)
  const leftGain = ctx.createGain()
  const rightGain = ctx.createGain()
  const merger = ctx.createChannelMerger(2)
  source.connect(stereo)
  stereo.connect(splitter)
  splitter.connect(leftGain, 0)
  splitter.connect(rightGain, 1)
  leftGain.connect(merger, 0, 0)
  rightGain.connect(merger, 0, 1)
  merger.connect(ctx.destination)
  audioChannelGraph = { ctx, leftGain, rightGain }
  return audioChannelGraph
}

function resumeAudioChannelGraph() {
  if (audioChannelGraph?.ctx?.state === 'suspended') {
    audioChannelGraph.ctx.resume().catch(() => {})
  }
}

function updateChannelButtons() {
  const leftMuted = state.channelMode === 'left'
  const rightMuted = state.channelMode === 'right'
  if (els.playerMuteLeft) {
    els.playerMuteLeft.classList.toggle('is-muted-channel', leftMuted)
    els.playerMuteLeft.setAttribute('aria-pressed', leftMuted ? 'true' : 'false')
    els.playerMuteLeft.setAttribute('aria-label', leftMuted ? '恢复左声道' : '禁用左声道')
    els.playerMuteLeft.title = leftMuted ? '已禁用左声道（点击恢复）' : '禁用左声道'
  }
  if (els.playerMuteRight) {
    els.playerMuteRight.classList.toggle('is-muted-channel', rightMuted)
    els.playerMuteRight.setAttribute('aria-pressed', rightMuted ? 'true' : 'false')
    els.playerMuteRight.setAttribute('aria-label', rightMuted ? '恢复右声道' : '禁用右声道')
    els.playerMuteRight.title = rightMuted ? '已禁用右声道（点击恢复）' : '禁用右声道'
  }
}

function setChannelMode(targetSide) {
  const next = state.channelMode === targetSide ? 'both' : targetSide
  if (next !== 'both') {
    let graph = null
    try {
      graph = ensureAudioChannelGraph()
    } catch {
      graph = null
    }
    if (!graph) {
      snack('当前浏览器不支持单独禁用声道', { duration: 2400 })
      return
    }
  }
  state.channelMode = next
  applyChannelGains()
  updateChannelButtons()
  const message = next === 'left'
    ? '已禁用左声道（仅播放右声道）'
    : next === 'right'
      ? '已禁用右声道（仅播放左声道）'
      : '已恢复双声道播放'
  snack(message, { duration: 1600 })
}

function applyChannelGains() {
  const graph = audioChannelGraph
  if (!graph) return
  resumeAudioChannelGraph()
  const left = state.channelMode === 'left' ? 0 : 1
  const right = state.channelMode === 'right' ? 0 : 1
  if (graph.ctx.state === 'running') {
    const now = graph.ctx.currentTime
    graph.leftGain.gain.setTargetAtTime(left, now, 0.015)
    graph.rightGain.gain.setTargetAtTime(right, now, 0.015)
  } else {
    graph.leftGain.gain.value = left
    graph.rightGain.gain.value = right
  }
}

function fitPlayerCover() {
  const wrap = els.playerCoverWrap
  const image = els.playerCover
  const layout = els.playerLayout
  if (!wrap || !layout || !image?.naturalWidth || !image.naturalHeight) return
  if (els.playerDialog.hidden || !layout.clientHeight) return
  const available = Math.min(420, (() => {
    wrap.style.width = '100%'
    wrap.style.height = 'auto'
    return wrap.getBoundingClientRect().width
  })())
  if (!available) return
  const ratio = image.naturalWidth / image.naturalHeight
  let width = available
  let height = width / ratio
  wrap.style.width = `${width}px`
  wrap.style.height = `${height}px`
  const overflow = layout.scrollHeight - layout.clientHeight
  if (overflow > 1) {
    height = Math.max(120, height - overflow - 2)
    width = Math.min(available, height * ratio)
    wrap.style.width = `${width}px`
    wrap.style.height = `${height}px`
  }
}

function playCurrent() {
  const player = state.player
  if (!player) return
  const track = player.tracks[player.index]
  if (!track) return
  sleepTimer.expired = false
  const audio = els.audio
  audio.src = track.url
  audio.volume = state.volume
  audio.load()
  loadPlayerSubtitles(player.work.rj, track.path)
  els.playerEyebrow.textContent = `${player.work.meta?.circle?.name || 'UNKNOWN CIRCLE'} · ${player.index + 1} / ${player.tracks.length}`
  els.playerTrack.textContent = track.name
  els.playerTime.textContent = '0:00'
  els.playerDuration.textContent = '0:00'
  els.playerProgress.value = 0
  els.playerSeek.style.setProperty('--progress', '0')
  els.miniWave.parentElement.style.setProperty('--progress', '0')
  wavePhase = 0
  renderWave()
  updateMiniPlayer()
  updateMediaSession()
  markPlayingFile()
  syncFavoriteButtons()
  applyChannelGains()
  updateChannelButtons()
  if (state.view === 'favorites') renderFavorites()
  audio.play().catch(() => {
    snack('浏览器阻止了自动播放，点播放键继续', { duration: 2400 })
  })
}

const subtitles = {
  mode: localStorage.getItem('rj-subtitles') === 'off' ? 'off' : 'auto',
  tracks: [], cues: [], rj: '', lookup: null, load: null,
}

function syncPlayerSubtitle() {
  const time = els.audio.currentTime
  const caption = subtitles.cues.filter((cue) => (
    cue.start <= time && (cue.end === null || time < cue.end)
  )).map((cue) => cue.text).join('\n')
  els.caption.hidden = !subtitles.cues.length
  if (els.caption.textContent !== caption) els.caption.textContent = caption
}

function subtitleStatus(message) {
  els.subtitleStatus.textContent = message
  els.subtitleStatus.hidden = !message
}

function subtitleOption(value, label) {
  const option = document.createElement('md-select-option')
  option.value = value
  option.displayText = label
  option.innerHTML = `<div slot="headline">${esc(label)}</div>`
  return option
}

async function loadPlayerSubtitles(rj, path) {
  subtitles.lookup?.abort()
  subtitles.load?.abort()
  const lookup = new AbortController()
  subtitles.lookup = lookup
  subtitles.tracks = []
  subtitles.cues = []
  subtitles.rj = rj
  if (subtitles.mode !== 'off') subtitles.mode = 'auto'
  const autoOption = subtitleOption('auto', '自动')
  const offOption = subtitleOption('off', '关闭')
  els.subtitleTrack.replaceChildren(autoOption, offOption)
  els.subtitleTrack.selectItem(subtitles.mode === 'off' ? offOption : autoOption)
  for (const button of els.subtitleButtons) button.hidden = true
  subtitleStatus('')
  syncPlayerSubtitle()
  try {
    const query = new URLSearchParams({ rj, audio: path })
    const { tracks } = await api(`/api/subtitles?${query}`, { signal: lookup.signal })
    if (lookup.signal.aborted) return
    subtitles.tracks = tracks
    els.subtitleTrack.append(...tracks.map((track) => subtitleOption(track.path, track.path)))
    for (const button of els.subtitleButtons) button.hidden = !tracks.length
    await loadSelectedSubtitle()
  } catch (error) {
    if (!lookup.signal.aborted) subtitleStatus(error.message)
  }
}

async function loadSelectedSubtitle() {
  subtitles.load?.abort()
  subtitles.cues = []
  syncPlayerSubtitle()
  subtitleStatus('')
  if (subtitles.mode === 'off' || !subtitles.tracks.length) return
  const [first, second] = subtitles.tracks
  const automatic = subtitles.mode === 'auto'
  if (automatic && first.priority === second?.priority) {
    subtitleStatus('找到多个匹配的字幕，请选择一项。')
    return
  }
  const load = new AbortController()
  subtitles.load = load
  try {
    const query = new URLSearchParams({ rj: subtitles.rj, subtitle: automatic ? first.path : subtitles.mode })
    const { cues } = await api(`/api/subtitles?${query}`, { signal: load.signal })
    if (load.signal.aborted) return
    subtitles.cues = cues
    if (!cues.length) subtitleStatus('这份字幕没有可显示的内容。')
    syncPlayerSubtitle()
  } catch (error) {
    if (!load.signal.aborted) subtitleStatus(error.message)
  }
}

function updateMiniPlayer() {
  const player = state.player
  const track = player?.tracks[player.index]
  const fullOpen = !els.playerDialog.hidden
  els.miniPlayerAnchor.hidden = !track
  els.miniPlayer.toggleAttribute('inert', fullOpen)
  document.body.classList.toggle('has-mini', Boolean(track && !fullOpen))
  if (!player || !track) return
  els.miniTrack.textContent = track.name
  els.miniWork.textContent = `${player.work.meta?.circle?.name || 'UNKNOWN CIRCLE'} · ${player.work.meta?.title || player.work.rj}`
  els.miniCover.hidden = !player.work.cover
  els.miniCover.src = player.work.cover || ''
  els.miniWave.value = els.playerProgress.value
}

function playerClip(rect) {
  const top = Math.max(0, Math.round(rect.top))
  const right = Math.max(0, Math.round(window.innerWidth - rect.right))
  const bottom = Math.max(0, Math.round(window.innerHeight - rect.bottom))
  const left = Math.max(0, Math.round(rect.left))
  return `inset(${top}px ${right}px ${bottom}px ${left}px round 16px)`
}

function expandPlayer() {
  if (!state.player || !els.playerDialog.hidden) return
  const origin = els.miniPlayerAnchor.getBoundingClientRect()
  els.playerDialog.hidden = false
  updateMiniPlayer()
  document.body.classList.add('player-open')
  requestAnimationFrame(updatePlayerWorkMarquee)
  requestAnimationFrame(fitPlayerCover)
  els.playerClose.focus({ preventScroll: true })
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
  els.playerDialog.animate(
    [
      { clipPath: playerClip(origin), opacity: 0.35 },
      { clipPath: 'inset(0px 0px 0px 0px round 0px)', opacity: 1 },
    ],
    { duration: 320, easing: 'cubic-bezier(0.2, 0, 0, 1)' },
  )
}

function collapsePlayer(immediate = false) {
  if (els.playerDialog.hidden) {
    updateMiniPlayer()
    return
  }
  const finish = () => {
    els.playerDialog.hidden = true
    document.body.classList.remove('player-open')
    updateMiniPlayer()
  }
  if (immediate || window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    finish()
    return
  }
  const origin = els.miniPlayerAnchor.getBoundingClientRect()
  const animation = els.playerDialog.animate(
    [
      { clipPath: 'inset(0px 0px 0px 0px round 0px)', opacity: 1 },
      { clipPath: playerClip(origin), opacity: 0.35 },
    ],
    { duration: 260, easing: 'cubic-bezier(0.4, 0, 0.2, 1)' },
  )
  animation.onfinish = finish
}

function updatePlayerMeta() {
  const player = state.player
  if (!player) return
  const track = player.tracks[player.index]
  if (!track) return
  updateMediaSession()
}

function updateMediaSession() {
  const player = state.player
  if (!player || !('mediaSession' in navigator)) return
  const track = player.tracks[player.index]
  if (!track) return
  if (typeof MediaMetadata === 'undefined') return
  const meta = player.work.meta
  navigator.mediaSession.metadata = new MediaMetadata({
    title: track.name,
    artist: meta?.circle?.name || '',
    album: meta?.title || player.work.rj,
    artwork: player.work.cover
      ? [{ src: player.work.cover, sizes: '560x420', type: 'image/jpeg' }]
      : [],
  })
  navigator.mediaSession.setActionHandler('play', () => els.audio.play())
  navigator.mediaSession.setActionHandler('pause', () => els.audio.pause())
  navigator.mediaSession.setActionHandler('previoustrack', () => playerStep(-1))
  navigator.mediaSession.setActionHandler('nexttrack', () => playerStep(1))
  navigator.mediaSession.setActionHandler('seekto', (event) => {
    if (Number.isFinite(event.seekTime)) els.audio.currentTime = event.seekTime
  })
}

function playerStep(delta) {
  const player = state.player
  if (!player || !player.tracks.length) return
  player.index = (player.index + delta + player.tracks.length) % player.tracks.length
  playCurrent()
}

const sleepTimer = { value: '00:30', deadline: 0, timeout: 0, expired: false }
const sleepTimerClock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })

function updateSleepTimerButton() {
  const active = Boolean(sleepTimer.deadline)
  const label = active ? `睡眠定时 · 将于${sleepTimerClock.format(sleepTimer.deadline)}暂停播放` : '睡眠定时'
  els.sleepTimerTrigger.classList.toggle('is-active', active)
  els.sleepTimerTrigger.setAttribute('aria-label', label)
  els.sleepTimerTrigger.title = label
  els.sleepTimerStop.hidden = !active
}

function clearSleepTimer() {
  window.clearTimeout(sleepTimer.timeout)
  sleepTimer.timeout = 0
  sleepTimer.deadline = 0
  sleepTimer.expired = false
  updateSleepTimerButton()
}

function checkSleepTimer() {
  if (!sleepTimer.deadline || Date.now() < sleepTimer.deadline) return false
  clearSleepTimer()
  sleepTimer.expired = true
  els.audio.pause()
  return true
}

function scheduleSleepTimer() {
  if (sleepTimer.deadline && !checkSleepTimer()) {
    sleepTimer.timeout = window.setTimeout(scheduleSleepTimer, Math.max(0, sleepTimer.deadline - Date.now()))
  }
}

function confirmSleepTimer() {
  const value = els.sleepTimerPicker.value
  const [hours, minutes] = value.split(':').map(Number)
  const duration = (hours * 60 + minutes) * 60_000
  if (!(duration > 0)) return
  clearSleepTimer()
  sleepTimer.value = value
  sleepTimer.deadline = Date.now() + duration
  updateSleepTimerButton()
  scheduleSleepTimer()
  els.sleepTimerDialog.close()
  snack(`将于${sleepTimerClock.format(sleepTimer.deadline)}暂停播放`)
}

function togglePlay() {
  if (!els.audio.src) return
  if (els.audio.paused) els.audio.play()
  else els.audio.pause()
}

function updatePlayButton() {
  const playing = !els.audio.paused
  els.playerPlay.classList.toggle('is-playing', playing)
  els.playerPlay.setAttribute('aria-label', playing ? '暂停' : '播放')
  els.playerPlay.setAttribute('aria-pressed', playing ? 'true' : 'false')
  els.miniPlay.querySelector('md-icon').textContent = playing ? 'pause' : 'play_arrow'
  els.miniPlay.setAttribute('aria-label', playing ? '暂停' : '播放')
  if (playing) startWaveAnimation()
}

function updateProgressFromAudio() {
  const duration = els.audio.duration
  const current = els.audio.currentTime
  const ratio = Number.isFinite(duration) && duration > 0 ? current / duration : 0
  els.playerProgress.value = ratio
  els.miniWave.value = ratio
  els.playerSeek.style.setProperty('--progress', String(ratio))
  els.miniWave.parentElement.style.setProperty('--progress', String(ratio))
  renderWave()
  els.playerTime.textContent = formatTime(current)
  els.playerDuration.textContent = formatTime(Number.isFinite(duration) ? duration : 0)
  els.playerSeek.setAttribute('aria-valuenow', String(Math.round(ratio * 100)))
  syncPlayerSubtitle()
}

function formatTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00'
  const total = Math.floor(seconds)
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = String(total % 60).padStart(2, '0')
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`
}

function seekAt(clientX) {
  const rect = els.playerSeek.getBoundingClientRect()
  if (!rect.width) return
  const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width))
  const duration = els.audio.duration
  if (Number.isFinite(duration) && duration > 0) {
    els.audio.currentTime = ratio * duration
    updateProgressFromAudio()
  }
}


/* ------------------------------------------------------------------
   Settings
   ------------------------------------------------------------------ */

function formatCacheSize(bytes) {
  if (typeof bytes !== 'number' || Number.isNaN(bytes) || bytes < 0) return '—'
  const gb = bytes / 1073741824
  if (gb >= 1) return `${gb.toFixed(2)} GB`
  if (bytes === 0) return '0.00 GB'
  return `${fmtSize(bytes)}（${gb.toFixed(2)} GB）`
}

async function openSettings() {
  await loadConfigState()
  if (els.themeSelect) els.themeSelect.value = currentTheme()
  els.scanDir.value = state.config.scan_dir || ''
  els.proxyMode.value = state.config.proxy || 'auto'
  els.proxyUrl.value = state.config.proxy_url || ''
  els.downloadProxyMode.value = state.config.download_proxy || 'inherit'
  els.downloadProxyUrl.value = state.config.download_proxy_url || ''
  if (els.downloadFileConcurrency) {
    els.downloadFileConcurrency.value = String(state.config.download_file_concurrency || 1)
  }
  if (els.downloadConcurrency) {
    els.downloadConcurrency.value = String(state.config.download_concurrency || 2)
  }
  els.nestedSwitch.selected = state.config.scan_nested !== false
  els.sizesSwitch.selected = state.config.scan_sizes === true
  els.dataDirEl.textContent = state.dataDir || 'data'
  if (els.dataSizeEl) els.dataSizeEl.textContent = formatCacheSize(state.dataSize)
  els.testResult.textContent = ''
  els.testResult.className = ''
  els.testResult.hidden = true
  toggleProxyUrl()
  els.logoutDevice.classList.toggle('hidden', Boolean(state.auth?.local))
  loadPairingInfo()
  loadDeviceList()
  if (!els.settingsDialog.open) els.settingsDialog.show()
  requestAnimationFrame(() => {
    els.settingsDialog.shadowRoot?.querySelector('.scroller')?.scrollTo(0, 0)
  })
}

async function loadDeviceList() {
  els.settingsDevices.classList.add('hidden')
  try {
    const data = await api('/api/auth/devices')
    const devices = data.devices || []
    els.deviceCount.textContent = String(devices.length)
    els.deviceEmpty.hidden = devices.length > 0
    els.deviceList.hidden = devices.length === 0
    els.deviceList.innerHTML = devices.map((device) => {
      const name = esc(device.name || 'Unknown device')
      const ip = esc(device.ip || '')
      const seen = device.lastSeen
        ? new Date(device.lastSeen * 1000).toLocaleDateString()
        : '—'
      return `<md-list-item>
        <md-icon slot="start">devices</md-icon>
        <div slot="headline">${name}${device.current ? ' · 当前' : ''}</div>
        <div slot="supporting-text">${ip} · 最近 ${seen}</div>
        <md-icon-button slot="end" data-revoke-device="${esc(device.id)}" aria-label="移除 ${name}">
          <md-icon>delete</md-icon>
        </md-icon-button>
      </md-list-item>`
    }).join('')
    els.settingsDevices.classList.remove('hidden')
  } catch {
    /* non-host devices cannot manage other devices */
  }
}

async function loadPairingInfo() {
  els.settingsPairing.classList.add('hidden')
  try {
    const data = await api('/api/auth/pin')
    els.pairingCode.textContent = data.pin
    const minutes = Math.max(1, Math.round((data.expires * 1000 - Date.now()) / 60000))
    els.pairingHint.textContent = `在要配对的设备上输入这 6 位数字，约 ${minutes} 分钟内有效。`
    els.settingsPairing.classList.remove('hidden')
  } catch {
    /* non-host devices have no access to the pairing code */
  }
}

function toggleProxyUrl() {
  els.proxyUrl.classList.toggle('hidden', els.proxyMode.value !== 'manual')
  els.downloadProxyUrl.classList.toggle('hidden', els.downloadProxyMode.value !== 'manual')
}

function readConcurrencyInputs({ strict = false } = {}) {
  const parseField = (el, fallback, label) => {
    const raw = String(el?.value ?? '').trim()
    if (!raw) {
      if (strict) throw new Error(`请输入${label}（1–99 的整数）`)
      return fallback
    }
    if (!/^\d+$/.test(raw)) {
      if (strict) throw new Error(`${label}必须是 1–99 的整数`)
      return fallback
    }
    const num = Number(raw)
    if (num < 1 || num > 99) {
      if (strict) throw new Error(`${label}必须在 1–99 之间`)
      return Math.max(1, Math.min(99, num))
    }
    return num
  }
  return {
    download_file_concurrency: parseField(
      els.downloadFileConcurrency,
      Number(state.config.download_file_concurrency) || 1,
      '单文件并发数',
    ),
    download_concurrency: parseField(
      els.downloadConcurrency,
      Number(state.config.download_concurrency) || 2,
      '总并发数',
    ),
  }
}

async function saveSettings({ strictConcurrency = false } = {}) {
  const concurrency = readConcurrencyInputs({ strict: strictConcurrency })
  const payload = {
    scan_dir: els.scanDir.value.trim(),
    proxy: els.proxyMode.value,
    proxy_url: els.proxyUrl.value.trim(),
    download_proxy: els.downloadProxyMode.value,
    download_proxy_url: els.downloadProxyUrl.value.trim(),
    download_concurrency: concurrency.download_concurrency,
    download_file_concurrency: concurrency.download_file_concurrency,
    scan_nested: els.nestedSwitch.selected,
    scan_sizes: els.sizesSwitch.selected,
  }
  const result = await api('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  state.config = result.config || payload
  if (els.downloadFileConcurrency) {
    els.downloadFileConcurrency.value = String(state.config.download_file_concurrency || 1)
  }
  if (els.downloadConcurrency) {
    els.downloadConcurrency.value = String(state.config.download_concurrency || 2)
  }
  return result
}

async function saveConcurrencySettings() {
  const concurrency = readConcurrencyInputs({ strict: true })
  const result = await api('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(concurrency),
  })
  state.config = { ...state.config, ...(result.config || concurrency) }
  if (els.downloadFileConcurrency) {
    els.downloadFileConcurrency.value = String(state.config.download_file_concurrency || 1)
  }
  if (els.downloadConcurrency) {
    els.downloadConcurrency.value = String(state.config.download_concurrency || 2)
  }
  return result
}

/* ------------------------------------------------------------------
   Cloud downloads
   ------------------------------------------------------------------ */

function applyView(push = true) {
  const downloads = state.view === 'downloads'
  const favorites = state.view === 'favorites'
  els.collection.hidden = downloads || favorites
  els.downloadsPage.hidden = !downloads
  if (els.favoritesPage) els.favoritesPage.hidden = !favorites
  $('#search-trigger').hidden = downloads || favorites
  $('#downloads-trigger').classList.toggle('is-active', downloads)
  $('#favorites-trigger')?.classList.toggle('is-active', favorites)
  document.title = downloads
    ? '下载管理 — rj-library+'
    : favorites
      ? '音频收藏 — rj-library+'
      : 'rj-library+'
  if (push) {
    const next = downloads ? '/downloads' : favorites ? '/favorites' : '/'
    if (location.pathname !== next) history.pushState({}, '', next)
  }
  if (downloads) startDownloadsPoll()
  else stopDownloadsPoll()
}

function navigateView(view) {
  const nextView = view === 'downloads' ? 'downloads' : view === 'favorites' ? 'favorites' : 'library'
  if (nextView !== state.view) {
    if (nextView === 'downloads') state.downloadsPage = 1
    else if (nextView === 'favorites') state.favoritesPage = 1
  }
  state.view = nextView
  applyView(true)
  if (state.view === 'downloads') loadDownloads()
  else if (state.view === 'favorites') loadFavorites()
  else refresh({ rescan: true })
}

function favoriteKey(rj, path) {
  return `${String(rj || '').trim().toUpperCase()}::${String(path || '').trim()}`
}

function isTrackFavorited(rj, path) {
  if (!rj || !path) return false
  return state.favorites.has(favoriteKey(rj, path))
}

function applyFavoriteState(data) {
  const items = Array.isArray(data?.items) ? data.items : []
  state.favorites = new Set(items.map((item) => favoriteKey(item.rj, item.path)))
  if (Array.isArray(data?.works)) {
    state.favoriteWorks = data.works
    state.favoritesPagination = data.pagination || null
    if (state.favoritesPagination) state.favoritesPage = state.favoritesPagination.page
  }
  syncFavoriteButtons()
  if (state.view === 'favorites' || els.favoritesList?.children.length) {
    renderFavorites()
  }
}

function renderListPager(pager, label, prev, next, pagination, total, unit) {
  if (!pager || !label || !prev || !next) return
  const pages = pagination?.pages || 1
  pager.hidden = pages <= 1
  if (pages <= 1) return
  label.textContent = `第 ${pagination.page} / ${pages} 页 · ${total} ${unit}`
  prev.disabled = pagination.page <= 1
  next.disabled = pagination.page >= pages
}

function syncFavoriteButtons() {
  const track = state.player?.tracks[state.player.index]
  const rj = state.player?.work?.rj || ''
  const currentFav = Boolean(rj && track?.path && isTrackFavorited(rj, track.path))
  for (const button of [els.playerFavorite, els.miniFavorite]) {
    if (!button) continue
    button.classList.toggle('is-favorited', currentFav)
    button.setAttribute('aria-pressed', currentFav ? 'true' : 'false')
    button.setAttribute('aria-label', currentFav ? '取消收藏当前音频' : '收藏当前音频')
    button.disabled = !track
  }
  for (const button of els.filesList?.querySelectorAll('.file-fav') || []) {
    const fav = isTrackFavorited(button.dataset.favRj, button.dataset.favPath)
    button.classList.toggle('is-favorited', fav)
    button.setAttribute('aria-pressed', fav ? 'true' : 'false')
    button.setAttribute('aria-label', fav ? '取消收藏音频' : '收藏音频')
  }
}

async function loadFavorites({ quiet = false } = {}) {
  if (state.favoritesLoading) return
  state.favoritesLoading = true
  try {
    const params = new URLSearchParams({
      page: String(state.favoritesPage),
      page_size: String(state.pageSize),
    })
    const data = await api(`/api/favorites?${params}`)
    applyFavoriteState(data)
  } catch (error) {
    if (!quiet) snack(`无法读取音频收藏：${error.message}`, { duration: 3000 })
  } finally {
    state.favoritesLoading = false
  }
}

async function toggleFavorite(rj, path, name = '') {
  const cleanRj = String(rj || '').trim().toUpperCase()
  const cleanPath = String(path || '').trim()
  if (!cleanRj || !cleanPath) return
  try {
    const data = await api('/api/favorites', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        rj: cleanRj,
        path: cleanPath,
        name,
        page: state.favoritesPage,
        page_size: state.pageSize,
      }),
    })
    applyFavoriteState(data)
    snack(data.favorited ? '已收藏单条音频' : '已取消收藏', { duration: 1500 })
  } catch (error) {
    snack(`操作失败：${error.message}`, { duration: 2600 })
  }
}

function toggleCurrentTrackFavorite() {
  const player = state.player
  const track = player?.tracks?.[player.index]
  const rj = player?.work?.rj
  if (!rj || !track?.path) return
  toggleFavorite(rj, track.path, track.name || '')
}

function renderFavorites() {
  if (!els.favoritesList || !els.favoritesEmpty || !els.favoritesSummary) return
  const works = state.favoriteWorks || []
  const pagination = state.favoritesPagination
  const totalTracks = pagination?.totalTracks
    ?? works.reduce((sum, work) => sum + (work.tracks?.length || 0), 0)
  const totalWorks = pagination?.total ?? works.length
  els.favoritesEmpty.hidden = totalTracks > 0
  els.favoritesList.hidden = totalTracks === 0
  els.favoritesSummary.textContent = totalTracks
    ? `${totalWorks} 部作品 · ${totalTracks} 条收藏音频`
    : '还没有收藏的单条音频'
  renderListPager(
    els.favoritesPager,
    els.favoritesPagerLabel,
    els.favoritesPrev,
    els.favoritesNext,
    pagination,
    totalWorks,
    '部作品',
  )
  if (!totalTracks) {
    els.favoritesList.replaceChildren()
    return
  }
  const activeRj = state.player?.work?.rj || ''
  const activePath = state.player?.tracks?.[state.player.index]?.path || ''
  els.favoritesList.innerHTML = works.map((work) => {
    const tracks = work.tracks || []
    const cover = work.cover
      ? `<img src="${esc(work.cover)}" alt="" loading="lazy" decoding="async" />`
      : '<md-icon>headphones</md-icon>'
    const trackMarkup = tracks.map((track, idx) => {
      const playing = activeRj === work.rj && activePath === track.path
      const missing = !track.exists
      return `<li class="fav-track-row${playing ? ' is-playing' : ''}${missing ? ' is-missing' : ''}" data-fav-play-rj="${esc(work.rj)}" data-fav-play-path="${esc(track.path)}">
        <button class="fav-track-play" type="button"${missing ? ' disabled' : ''}>
          <span class="fav-track-num">${idx + 1}</span>
          <span class="fav-track-copy">
            <strong class="fav-track-name">${esc(track.name)}</strong>
            <span class="fav-track-sub">${track.folder ? esc(track.folder) : '根目录'}${missing ? ' · 文件已不在本地' : ''}</span>
          </span>
          <md-icon class="fav-track-play-icon" aria-hidden="true">${playing ? 'graphic_eq' : 'play_arrow'}</md-icon>
        </button>
        <md-icon-button
          class="fav-btn is-favorited fav-track-remove"
          data-fav-rj="${esc(work.rj)}"
          data-fav-path="${esc(track.path)}"
          data-fav-name="${esc(track.name)}"
          aria-label="取消收藏 ${esc(track.name)}"
          aria-pressed="true">
          <md-icon>star</md-icon>
        </md-icon-button>
      </li>`
    }).join('')
    return `<md-card type="outlined" class="fav-work-card">
      <div class="fav-work-head">
        <div class="fav-work-cover" aria-hidden="true">${cover}</div>
        <div class="fav-work-meta">
          <div class="fav-work-badges">
            <span class="download-task-rj">${esc(work.rj)}</span>
            <span class="fav-work-count">${tracks.length} 条音频</span>
          </div>
          <h2>${esc(work.title || work.rj)}</h2>
          ${work.circle ? `<p class="fav-work-circle">${esc(work.circle)}</p>` : ''}
        </div>
        <div class="fav-work-actions">
          <md-button color="tonal" data-fav-open-work="${esc(work.rj)}"${work.available ? '' : ' disabled'}>
            <md-icon slot="icon">open_in_new</md-icon>
            作品详情
          </md-button>
        </div>
      </div>
      <ol class="fav-track-list">${trackMarkup}</ol>
    </md-card>`
  }).join('')
}

async function openWorkFromFavorites(rj) {
  let work = state.works.find((item) => item.rj === rj)
  if (!work) {
    try {
      const data = await api(`/api/library?q=${encodeURIComponent(rj)}&page_size=24`)
      work = (data.works || []).find((item) => item.rj === rj)
      if (work && !state.works.some((item) => item.rj === rj)) {
        state.works.push(work)
      }
    } catch {
      /* ignore */
    }
  }
  if (!work) {
    snack(`未在当前收藏目录中找到 ${rj}`, { duration: 2400 })
    return
  }
  openDetail(rj)
}

const DOWNLOAD_COMPLETION_ACTIVE_MS = 3000

function scheduleDownloadCompletions(delay) {
  const completions = state.downloadCompletions
  if (completions.timer) clearTimeout(completions.timer)
  completions.timer = 0
  const wait = delay ?? (state.downloadsActive > 0 ? DOWNLOAD_COMPLETION_ACTIVE_MS : null)
  if (wait === null) return
  completions.timer = window.setTimeout(async () => {
    completions.timer = 0
    await loadDownloadCompletions()
    scheduleDownloadCompletions()
  }, wait)
}

async function loadDownloadCompletions() {
  const completions = state.downloadCompletions
  if (!els.authGate.hidden || document.hidden || completions.loading) return
  completions.loading = true
  try {
    const { tasks = [], active } = await api('/api/downloads/completed')
    // Only poll while something is actually downloading. When the queue is
    // idle the scheduler stops completely; returning to the tab or opening
    // the downloads page triggers a fresh check.
    if (typeof active === 'number') state.downloadsActive = active
    if (!els.authGate.hidden) return
    if (!completions.seen) {
      completions.seen = new Set(tasks.map((task) => task.id))
      return
    }
    if (document.hidden) return
    const works = new Set()
    for (const task of tasks) {
      if (completions.seen.has(task.id)) continue
      completions.seen.add(task.id)
      works.add(task.rj)
    }
    if (works.size) snack(`${[...works].join('、')} 下载完成`)
  } catch {
    // Retry on the next poll without interrupting playback.
  } finally {
    completions.loading = false
  }
}

async function loadDownloads({ quiet = false } = {}) {
  if (state.downloadsLoading) return
  if (!quiet) state.downloadsCoverPollCount = 0
  state.downloadsLoading = true
  try {
    const params = new URLSearchParams({
      page: String(state.downloadsPage),
      page_size: String(state.pageSize),
    })
    const data = await api(`/api/downloads?${params}`)
    state.downloads = data.tasks || []
    state.downloadsActive = Number(data.active) || 0
    state.downloadsPagination = data.pagination || null
    state.downloadsStats = data.stats || null
    if (state.downloadsPagination) state.downloadsPage = state.downloadsPagination.page
    state.downloadsCoverPending = state.downloads.some((task) => !task.cover && task.coverPending)
    renderDownloads()
    if (state.downloadsActive > 0) scheduleDownloadCompletions(DOWNLOAD_COMPLETION_ACTIVE_MS)
    if (state.view === 'downloads' && (
      state.downloadsActive > 0
      || (state.downloadsCoverPending && state.downloadsCoverPollCount < 12)
    )) {
      startDownloadsPoll()
    } else {
      stopDownloadsPoll()
    }
  } catch (error) {
    if (!quiet) snack(`无法读取下载任务：${error.message}`, { duration: 3000 })
  } finally {
    state.downloadsLoading = false
  }
}

function startDownloadsPoll() {
  stopDownloadsPoll()
  const needsCoverPoll = state.downloadsCoverPending && state.downloadsCoverPollCount < 12
  if (state.view !== 'downloads' || (state.downloadsActive <= 0 && !needsCoverPoll)) return
  state.downloadsTimer = window.setTimeout(async () => {
    state.downloadsTimer = 0
    if (state.view !== 'downloads') return
    if (state.downloadsActive <= 0 && state.downloadsCoverPending) {
      state.downloadsCoverPollCount += 1
    }
    await loadDownloads({ quiet: true })
    startDownloadsPoll()
  }, 1500)
}

function stopDownloadsPoll() {
  if (state.downloadsTimer) clearTimeout(state.downloadsTimer)
  state.downloadsTimer = 0
}

function downloadStatusLabel(status) {
  return ({
    queued: '排队中',
    downloading: '下载中',
    verify_queued: '待校验',
    verifying: '哈希校验中',
    remote_verifying: '云端校验中',
    paused: '已暂停',
    finished: '已完成',
    failed: '失败',
    cancelled: '已取消',
  })[status] || status
}

const downloadMarkup = new WeakMap()

function updateDownloadMarkup(element, markup) {
  if (downloadMarkup.get(element) === markup) return
  element.innerHTML = markup
  downloadMarkup.set(element, markup)
}

function renderDownloads() {
  const tasks = state.downloads
  const stats = state.downloadsStats || {}
  const total = stats.total ?? tasks.length
  els.downloadsEmpty.hidden = total > 0
  els.downloadTaskList.hidden = total === 0
  const running = stats.running
    ?? tasks.filter((task) => ['queued', 'downloading'].includes(task.state)).length
  const paused = stats.paused ?? tasks.filter((task) => task.state === 'paused').length
  const completed = stats.completed ?? tasks.filter((task) => task.state === 'finished').length
  els.downloadsSummary.textContent = total
    ? `${total} 个任务 · ${running} 个进行中 · ${completed} 个已完成`
    : '没有下载任务'
  renderListPager(
    els.downloadsPager,
    els.downloadsPagerLabel,
    els.downloadsPrev,
    els.downloadsNext,
    state.downloadsPagination,
    total,
    '个任务',
  )
  const totalSpeed = stats.speed ?? tasks
    .filter((task) => task.state === 'downloading')
    .reduce((sum, task) => sum + (Number(task.speed) || 0), 0)
  if (els.downloadsTotalSpeed) {
    els.downloadsTotalSpeed.hidden = total === 0
    if (els.downloadsSpeedValue) {
      els.downloadsSpeedValue.textContent = totalSpeed > 0 ? fmtSpeed(totalSpeed) : '0 B/s'
    }
  }
  const canBulkControl = state.auth?.local !== false && (running > 0 || paused > 0)
  if (els.downloadsResumeAll) {
    els.downloadsResumeAll.hidden = !canBulkControl
    els.downloadsResumeAll.disabled = Boolean(state.downloadsBulkAction) || paused === 0
  }
  if (els.downloadsPauseAll) {
    els.downloadsPauseAll.hidden = !canBulkControl
    els.downloadsPauseAll.disabled = Boolean(state.downloadsBulkAction) || running === 0
  }
  const cards = new Map([...els.downloadTaskList.children].map((card) => [card.dataset.taskId, card]))
  for (const [index, task] of tasks.entries()) {
    let card = cards.get(task.id)
    if (card) {
      cards.delete(task.id)
    } else {
      card = document.createElement('md-card')
      card.className = 'download-task'
      card.setAttribute('type', 'outlined')
      card.dataset.taskId = task.id
      card.innerHTML = `<div class="download-task-main">
        <div class="download-task-icon" aria-hidden="true">
          <md-icon></md-icon>
          <img class="download-task-cover" alt="" decoding="async" hidden />
        </div>
        <div class="download-task-copy">
          <details>
            <summary class="download-task-summary">
              <div class="download-task-title-row"></div>
              <md-progress type="linear" aria-label="任务总进度"></md-progress>
              <div class="download-task-stats"></div>
            </summary>
            <ul class="download-task-files" aria-label="文件下载进度"></ul>
          </details>
          <div class="download-task-error" hidden></div>
          <div class="download-task-actions" hidden></div>
        </div>
      </div>`
    }
    updateDownloadTask(card, task)
    const position = els.downloadTaskList.children[index]
    if (position !== card) els.downloadTaskList.insertBefore(card, position || null)
  }
  for (const card of cards.values()) card.remove()
}

function updateDownloadTask(card, task) {
  const progress = task.state === 'finished' ? 1 : Math.max(0, Math.min(1, Number(task.progress) || 0))
  const counts = task.counts || {}
  const files = task.files || []
  const running = ['queued', 'downloading'].includes(task.state)
  const readyFiles = (counts.finished || 0) + (counts.verify_queued || 0)
    + (counts.verifying || 0) + (counts.remote_verifying || 0)
  const unknownTransfer = files.some((file) => !Number(file.size) && ['pending', 'downloading'].includes(file.status))
  const transferComplete = !unknownTransfer && (progress === 1 || (
    !Number(task.totalBytes) && task.fileCount > 0 && readyFiles === task.fileCount
  ))
  const checking = running && transferComplete && (counts.verifying > 0 || counts.remote_verifying > 0)
  const waiting = running && transferComplete && counts.verify_queued > 0
  const status = checking ? 'verifying' : waiting ? 'verify_queued' : task.state
  const waitingForHash = waiting && files.some((file) => file.status === 'verify_queued' && file.verifyPhase !== 'remote')
  const waitingLabel = waitingForHash ? '等待哈希校验' : '等待云端校验'
  const statusLabel = checking ? '校验中' : waiting ? waitingLabel : downloadStatusLabel(task.state)
  const percent = transferComplete ? 100 : Math.min(99, Math.round(progress * 100))
  const details = $('details', card)
  const summary = $('summary', details)
  const bar = $('md-progress', summary)
  bar.value = transferComplete ? 1 : progress
  bar.indeterminate = checking
  bar.setAttribute('aria-label', checking ? '任务哈希校验进度' : '任务总进度')
  const kindTag = task.repair
    ? '<span class="download-task-kind is-repair">云端修复</span>'
    : '<span class="download-task-kind is-normal">普通下载</span>'
  updateDownloadMarkup($('.download-task-title-row', summary), `
      <div class="download-task-title">
        <div class="download-task-meta">
          <span class="download-task-rj">${esc(task.rj)}</span>
          ${kindTag}
        </div>
        <h2>${esc(task.title || task.rj)}</h2>
      </div>
      <span class="download-status state-${esc(status)}">${esc(statusLabel)}</span>
      <md-icon class="disclosure-chevron" aria-hidden="true">expand_more</md-icon>`)
  updateDownloadMarkup($('.download-task-stats', summary), `
      <span>${percent}%</span>
      <span>${fmtSize(task.downloadedBytes)} / ${fmtSize(task.totalBytes)}</span>
      <span>${fmtSpeed(task.speed)}</span>
      <span>${counts.finished || 0} / ${task.fileCount} 个文件</span>`)
  if (details.open) renderDownloadFiles(details, task)
  const error = $('.download-task-error', card)
  error.hidden = !task.error
  error.textContent = task.error || ''
  const icon = $('.download-task-icon', card)
  icon.classList.toggle('state-finished', task.state === 'finished')
  const glyph = $('md-icon', icon)
  const name = task.state === 'finished' ? 'download_done' : 'cloud_download'
  if (glyph.textContent !== name) glyph.textContent = name
  const coverImg = $('.download-task-cover', icon)
  if (coverImg) {
    const nextCover = task.cover || ''
    if (coverImg.dataset.coverSrc !== nextCover) {
      coverImg.dataset.coverSrc = nextCover
      if (nextCover) {
        icon.classList.remove('has-cover')
        coverImg.hidden = false
        coverImg.onload = () => {
          coverImg.hidden = false
          icon.classList.add('has-cover')
        }
        coverImg.onerror = () => {
          coverImg.hidden = true
          icon.classList.remove('has-cover')
        }
        coverImg.src = nextCover
        if (coverImg.complete && coverImg.naturalWidth > 0) {
          coverImg.hidden = false
          icon.classList.add('has-cover')
        }
      } else {
        coverImg.removeAttribute('src')
        coverImg.hidden = true
        icon.classList.remove('has-cover')
      }
    } else if (nextCover && coverImg.complete && coverImg.naturalWidth > 0) {
      coverImg.hidden = false
      icon.classList.add('has-cover')
    }
  }

  if (card.dataset.state === task.state) return
  card.dataset.state = task.state
  const actionButtons = []
  if (['queued', 'downloading'].includes(task.state)) {
    actionButtons.push('<md-button color="tonal" data-download-action="pause"><md-icon slot="icon">pause</md-icon>暂停</md-button>')
    actionButtons.push('<md-button color="text" data-download-action="cancel">取消</md-button>')
  } else if (task.state === 'paused') {
    actionButtons.push('<md-button color="filled" data-download-action="resume"><md-icon slot="icon">play_arrow</md-icon>继续</md-button>')
    actionButtons.push('<md-button color="text" data-download-action="cancel">取消</md-button>')
  } else if (['failed', 'cancelled'].includes(task.state)) {
    actionButtons.push('<md-button color="filled" data-download-action="retry"><md-icon slot="icon">refresh</md-icon>重试</md-button>')
  }
  const actions = $('.download-task-actions', card)
  actions.hidden = !actionButtons.length
  actions.innerHTML = actionButtons.join('')
}

function renderDownloadFileProgress(slot, { path, progress, indeterminate, segments, useSegmented }) {
  if (useSegmented) {
    let bar = slot.firstElementChild
    if (!bar || !bar.classList.contains('download-segmented-progress') || bar.children.length !== segments.length) {
      slot.innerHTML = `<div class="download-segmented-progress" role="progressbar" aria-label="${esc(path)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(progress * 100)}">${segments.map((seg) => {
        const segSize = Math.max(1, Number(seg.size) || (Number(seg.end) - Number(seg.start) + 1) || 1)
        return `<span class="download-progress-seg" style="flex:${segSize}"><span class="download-progress-seg-fill"></span></span>`
      }).join('')}</div>`
      bar = slot.firstElementChild
    }
    bar.setAttribute('aria-valuenow', String(Math.round(progress * 100)))
    segments.forEach((seg, idx) => {
      const segEl = bar.children[idx]
      if (!segEl) return
      const segSize = Math.max(1, Number(seg.size) || (Number(seg.end) - Number(seg.start) + 1) || 1)
      const segDone = Math.min(segSize, Math.max(0, Number(seg.downloaded) || 0))
      const pct = Math.min(100, Math.max(0, (segDone / segSize) * 100))
      segEl.classList.toggle('is-done', seg.status === 'finished' || pct >= 100)
      segEl.classList.toggle('is-active', seg.status === 'downloading')
      segEl.classList.toggle('is-failed', seg.status === 'failed')
      const fill = segEl.firstElementChild
      if (fill) fill.style.width = `${pct.toFixed(2)}%`
    })
    return
  }

  let bar = slot.firstElementChild
  if (!bar || bar.tagName !== 'MD-PROGRESS') {
    slot.innerHTML = `<md-progress type="linear" aria-label="${esc(path)}"></md-progress>`
    bar = slot.firstElementChild
  }
  bar.value = progress
  bar.indeterminate = indeterminate
}

function renderDownloadFiles(details, task) {
  const files = task.files || []
  const list = $('.download-task-files', details)
  if (!files.length) {
    list.innerHTML = '<li class="download-task-file-stats">没有文件进度可显示</li>'
    return
  }
  const existing = new Map(
    [...list.children]
      .filter((row) => row.dataset.fileKey)
      .map((row) => [row.dataset.fileKey, row]),
  )
  files.forEach((file, idx) => {
    const fileKey = String(file.key || `${idx}:${file.name || ''}`)
    const path = [...(file.path || []), file.name].join('/')
    const size = Number(file.size) || 0
    const downloaded = Math.max(0, Number(file.downloaded) || 0)
    const finished = file.status === 'finished'
    const verifyQueued = file.status === 'verify_queued'
    const remoteQueued = verifyQueued && file.verifyPhase === 'remote'
    const verifying = file.status === 'verifying'
    const remoteVerifying = file.status === 'remote_verifying'
    const verifyTotal = Math.max(0, Number(file.verifyBytesTotal) || size)
    const verifyRead = Math.max(0, Number(file.verifyBytesRead) || 0)
    const transferProgress = size > 0 ? Math.min(downloaded / size, 1) : 0
    const hashProgress = verifyTotal > 0 ? Math.min(verifyRead / verifyTotal, 1) : 0
    const progress = finished ? 1 : verifying ? hashProgress : (remoteVerifying || verifyQueued) ? 1 : transferProgress
    const transferring = file.status === 'downloading' && task.state !== 'paused'
    const status = task.state === 'paused' && ['pending', 'downloading'].includes(file.status)
      ? '已暂停'
      : task.state === 'paused' && remoteQueued
        ? '已暂停 · 待云端校验'
        : task.state === 'paused' && verifyQueued
          ? '已暂停 · 待校验'
          : remoteQueued
            ? '待云端校验'
            : downloadStatusLabel(file.status === 'pending' ? 'queued' : file.status)
    const percent = verifying
      ? `${Math.round(progress * 100)}%`
      : size > 0 || finished ? `${Math.round(progress * 100)}%` : ''
    const bytes = downloaded < 1024 ? `${downloaded} B` : fmtSize(downloaded)
    const total = size < 1024 ? `${size} B` : fmtSize(size)
    const hashBytes = verifyRead < 1024 ? `${verifyRead} B` : fmtSize(verifyRead)
    const hashTotal = verifyTotal < 1024 ? `${verifyTotal} B` : fmtSize(verifyTotal)
    const amount = verifying
      ? `本地哈希 ${hashBytes} / ${hashTotal}`
      : remoteVerifying || remoteQueued ? '本地哈希完成，等待云端确认'
        : verifyQueued ? `已下载完成（${size > 0 ? total : bytes}），等待校验`
          : size > 0 ? `${bytes} / ${total}` : bytes
    const indeterminate = remoteVerifying || (transferring && size <= 0)
    const segments = Array.isArray(file.segments) ? file.segments : []
    const useSegmented = segments.length > 1 && !verifying && !remoteVerifying

    let row = existing.get(fileKey)
    if (row) {
      existing.delete(fileKey)
    } else {
      row = document.createElement('li')
      row.className = 'download-task-file'
      row.dataset.fileKey = fileKey
      row.innerHTML = `<div class="download-task-file-heading">
        <span class="download-task-file-path"></span>
        <span class="download-task-file-status"></span>
      </div>
      <div class="download-task-file-progress"></div>
      <div class="download-task-file-stats"></div>
      <p class="download-task-file-error" hidden></p>`
    }
    const pathEl = $('.download-task-file-path', row)
    if (pathEl.textContent !== path) pathEl.textContent = path
    const statusEl = $('.download-task-file-status', row)
    if (statusEl.textContent !== status) statusEl.textContent = status
    renderDownloadFileProgress($('.download-task-file-progress', row), {
      path,
      progress,
      indeterminate,
      segments,
      useSegmented,
    })
    const statsEl = $('.download-task-file-stats', row)
    const statsMarkup = `<span>${amount}</span>${percent ? `<span>${percent}</span>` : ''}`
    updateDownloadMarkup(statsEl, statsMarkup)
    const errorEl = $('.download-task-file-error', row)
    errorEl.hidden = !file.error
    if (errorEl.textContent !== (file.error || '')) errorEl.textContent = file.error || ''

    const position = list.children[idx]
    if (position !== row) list.insertBefore(row, position || null)
  })
  for (const stale of existing.values()) stale.remove()
  for (const child of [...list.children]) {
    if (!child.dataset.fileKey) child.remove()
  }
}

async function controlDownload(id, action) {
  try {
    await api('/api/downloads/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, action }),
    })
    await loadDownloads({ quiet: true })
  } catch (error) {
    snack(error.message, { duration: 3000 })
  }
}

async function controlAllDownloads(action) {
  if (state.downloadsBulkAction) return
  state.downloadsBulkAction = action
  renderDownloads()
  try {
    const data = await api('/api/downloads/control', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action }),
    })
    await loadDownloads({ quiet: true })
    const count = Number(data.affected || 0)
    const label = action === 'pause_all'
      ? (count ? `已暂停 ${count} 个任务` : '没有可暂停的任务')
      : (count ? `已开始 ${count} 个暂停任务` : '没有可继续的任务')
    snack(label, { duration: 2000 })
  } catch (error) {
    snack(error.message, { duration: 3000 })
  } finally {
    state.downloadsBulkAction = ''
    renderDownloads()
  }
}

function normalizedRj(value) {
  const digits = String(value || '').toUpperCase().replace(/^RJ[\s_-]?/, '').replace(/\D/g, '').slice(0, 8)
  return digits.length >= 6 ? `RJ${digits}` : ''
}

function integrityUnavailable(work) {
  const folderCount = work.files.filter((file) => file.kind === 'folder').length
  if (folderCount > 1) return '存在多个本地文件夹，无法校验。'
  if (!folderCount) return '请先解压到 RJ 文件夹，再进行云端校验。'
  return ''
}

const integrityLabels = {
  matched: '一致',
  missing: '缺失',
  mismatch: '不一致',
  unverified: '未能验证',
  extra: '本地额外文件',
}

const integrityIcons = {
  matched: 'check_circle',
  missing: 'error',
  mismatch: 'error',
  unverified: 'help',
  extra: 'add_circle',
}

const integrityStatusIcons = {
  idle: 'fact_check',
  queued: 'schedule',
  running: 'sync',
  success: 'check_circle',
  warning: 'warning',
  error: 'error',
}

function setIntegrityStatus(stateValue, title, detail = '') {
  els.integrityStatus.dataset.state = stateValue
  const icon = integrityStatusIcons[stateValue] || 'sync'
  if (els.integrityStatusIcon.textContent !== icon) els.integrityStatusIcon.textContent = icon
  if (els.integritySummary.textContent !== title) els.integritySummary.textContent = title
  if (els.integrityCurrent.textContent !== detail) els.integrityCurrent.textContent = detail
  els.integrityCurrent.hidden = !detail
}

function updateIntegrityCount(check) {
  const issues = (check.counts.missing || 0) + (check.counts.mismatch || 0) + (check.counts.unverified || 0)
  const extras = check.counts.extra || 0
  const matched = check.counts.matched || 0
  const parts = []
  if (matched) parts.push(`${matched} 一致`)
  if (issues) parts.push(`${issues} 异常`)
  if (extras) parts.push(`${extras} 额外`)
  els.integrityCount.textContent = parts.join(' · ')
}

function integrityRecordTime(value) {
  const date = new Date(Number(value || 0) * 1000)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

function integrityRecordDetails(record) {
  const parts = []
  if (record.matched) parts.push(`${record.matched} 个一致`)
  for (const key of ['missing', 'mismatch', 'unverified']) {
    if (record[key]) parts.push(`${record[key]} 个${integrityLabels[key]}`)
  }
  if (record.extras) parts.push(`${record.extras} 个本地额外文件`)
  return parts.length ? parts.join(' · ') : '没有可比对文件'
}

function integrityRecordLabel(status) {
  return status === 'passed' ? '已通过' : status === 'warning' ? '有额外文件' : '未通过'
}

function integrityRecordIcon(status) {
  return status === 'passed' ? 'verified' : status === 'warning' ? 'warning' : 'error'
}

function integrityRepairButton(record) {
  const recordId = record?.taskId || String(record?.completedAt || '')
  if (state.auth?.local === false || record?.status !== 'failed' || !(record.missing || record.mismatch)) return ''
  return `<md-button color="tonal" data-act="integrity-repair" data-record-id="${esc(recordId)}">
    <md-icon slot="icon">cloud_download</md-icon>自动下载修复
  </md-button>`
}

function integrityHistoryKey(record) {
  return record.taskId || `legacy-${record.completedAt}`
}

function integrityHistoryRow(record, expanded) {
  const status = esc(record.status)
  const key = integrityHistoryKey(record)
  const summary = `<span class="integrity-history-icon" aria-hidden="true"><md-icon>${integrityRecordIcon(record.status)}</md-icon></span>
    <span class="integrity-history-copy">
      <time datetime="${esc(new Date(Number(record.completedAt || 0) * 1000).toISOString())}">${integrityRecordTime(record.completedAt)}</time>
      <span>${esc(integrityRecordDetails(record))}</span>
    </span>
    <span class="integrity-history-badge">${integrityRecordLabel(record.status)}</span>`
  if (record.status === 'passed') return `<li data-status="${status}"><div class="integrity-history-row">${summary}</div></li>`

  const issues = [
    ...(record.issues || []),
    ...(record.extraPaths || []).map((path) => ({ path, status: 'extra' })),
  ]
  const empty = record.taskId && !Array.isArray(record.issues) ? '正在读取异常文件…' : '这次校验没有保存逐文件详情。'
  const files = issues.length ? `<ul class="integrity-files" aria-label="异常文件">${issues.map(({ path, status, reason }) => `
    <li data-status="${esc(status)}">
      <md-icon aria-hidden="true">${integrityIcons[status] || 'help'}</md-icon>
      <span class="integrity-file-name">${esc(path)}</span>
      <strong class="integrity-badge">${esc(integrityLabels[status] || status)}</strong>
      ${reason ? `<small>${esc(reason)}</small>` : ''}
    </li>`).join('')}</ul>` : `<p class="integrity-history-empty" role="status">${empty}</p>`
  return `<li data-status="${status}">
    <details data-record-key="${esc(key)}"${expanded.has(key) ? ' open' : ''}>
      <summary class="integrity-history-row">${summary}<md-icon class="disclosure-chevron" aria-hidden="true">expand_more</md-icon></summary>
      <div class="integrity-history-issues">${files}</div>
    </details>
  </li>`
}

function integrityHistorySection(work, expanded = new Set()) {
  const records = [...(work.integrityHistory || [])]
    .sort((a, b) => Number(b.completedAt || 0) - Number(a.completedAt || 0))
  const body = records.length
    ? `<ol class="integrity-history-list">${records.map((record) => integrityHistoryRow(record, expanded)).join('')}</ol>`
    : '<p class="integrity-history-empty">还没有完成过云端校验。</p>'
  return `<section class="detail-integrity-history" id="detail-integrity-history">
    <div class="integrity-history-head">
      <h4>校验记录</h4>
      <span>${records.length ? `${records.length} 次` : '暂无'}</span>
    </div>
    ${integrityUnavailable(work) ? '' : integrityRepairButton(records[0])}
    ${body}
  </section>`
}

function integrityCardBadge(work) {
  const record = work.integrity
  if (!record) return ''
  const passed = record.status === 'passed'
  return `<span class="work-integrity ${passed ? 'is-passed' : 'is-warning'}">
    <md-icon>${passed ? 'verified' : 'warning'}</md-icon>
    ${passed ? '已校验' : '校验异常'}
  </span>`
}

function updateWorkIntegrityBadge(work) {
  const card = document.querySelector(`.work-card[data-rj="${work.rj}"]`)
  const right = card?.querySelector('.work-badge-right')
  if (!right) return
  const existing = right.querySelector('.work-integrity')
  const html = integrityCardBadge(work)
  if (existing) {
    existing.outerHTML = html
  } else if (html) {
    right.insertAdjacentHTML('beforeend', html)
  }
}

function updateDetailIntegrityHistory(work) {
  const host = $('#detail-integrity-history')
  if (!host || state.detailRj !== work.rj) return
  const expanded = new Set([...host.querySelectorAll('details[open]')].map((details) => details.dataset.recordKey))
  const focusedKey = host.contains(document.activeElement) && document.activeElement.closest('[data-record-key]')?.dataset.recordKey
  host.outerHTML = integrityHistorySection(work, expanded)
  if (focusedKey) {
    const details = [...$('#detail-integrity-history').querySelectorAll('details')]
      .find((item) => item.dataset.recordKey === focusedKey)
    if (details) $('summary', details).focus({ preventScroll: true })
  }
}

const loadingIntegrityHistory = new WeakSet()

async function loadIntegrityHistoryFiles(disclosure) {
  const work = state.works.find((item) => item.rj === state.detailRj)
  const record = work?.integrityHistory?.find((item) => integrityHistoryKey(item) === disclosure.dataset.recordKey)
  if (!record?.taskId || Array.isArray(record.issues) || loadingIntegrityHistory.has(record)) return
  loadingIntegrityHistory.add(record)
  try {
    const { detail } = await api(`/api/integrity?id=${encodeURIComponent(record.taskId)}`)
    if (detail?.id === record.taskId && detail.state === 'completed') {
      record.issues = detail.results.filter((file) => file.status !== 'matched')
      record.extraPaths = detail.extras
    } else {
      const data = await api(`/api/library?q=${encodeURIComponent(work.rj)}`)
      const history = data.works.find((item) => item.rj === work.rj)?.integrityHistory
      const saved = history?.find((item) => item.taskId === record.taskId)
      record.issues = saved?.issues || []
      record.extraPaths = saved?.extraPaths || []
    }
    if (state.works.includes(work)) updateDetailIntegrityHistory(work)
  } catch (error) {
    const status = $('.integrity-history-empty', disclosure)
    if (status) status.textContent = `读取失败，收起后可重试。${error.message}`
  } finally {
    loadingIntegrityHistory.delete(record)
  }
}

function appendIntegrityResult(path, status, reason = '', before = null) {
  const row = document.createElement('li')
  row.dataset.status = status
  const icon = document.createElement('md-icon')
  icon.textContent = integrityIcons[status] || 'help'
  const name = document.createElement('span')
  name.className = 'integrity-file-name'
  name.textContent = path
  const label = document.createElement('strong')
  label.className = 'integrity-badge'
  label.textContent = integrityLabels[status]
  row.append(icon, name, label)
  if (reason) {
    const note = document.createElement('small')
    note.textContent = reason
    row.append(note)
  }
  els.integrityFiles.insertBefore(row, before)
  els.integrityDetails.hidden = false
  return row
}

function pendingIntegrityTask(rj) {
  return state.integrity.tasks.find((task) => task.rj === rj && (task.state === 'queued' || task.state === 'running'))
}

function integrityActionLabel(rj) {
  const task = pendingIntegrityTask(rj)
  if (task?.state === 'queued') return '查看排队进度'
  if (task?.state === 'running') return '查看校验进度'
  return '云端校验'
}

function setIntegrityPanelOpen(open, remember = true) {
  els.integrityPanel.hidden = !open
  els.integrityTrigger.setAttribute('aria-expanded', String(open))
  if (remember) sessionStorage.setItem('rj-integrity-panel', open ? 'open' : 'closed')
}

function integrityTaskLabel(task) {
  if (task.state === 'running') return '校验中'
  if (task.state === 'queued') return `排队第 ${task.position} 位`
  if (task.state === 'failed') return '校验中断'
  return integrityRecordLabel(task.record.status)
}

function renderIntegrityQueue(tasks, detail) {
  const check = state.integrity
  const markup = tasks.map((task) => `
    <li><button type="button" data-task-id="${esc(task.id)}" aria-pressed="${task.id === detail?.id}">
      <span>${esc(task.rj)}</span><span>${integrityTaskLabel(task)}</span>
    </button></li>`).join('')
  if (markup !== check.queueMarkup) {
    const focused = document.activeElement?.dataset.taskId
    els.integrityQueue.innerHTML = markup
    if (focused) [...els.integrityQueue.querySelectorAll('button')]
      .find((button) => button.dataset.taskId === focused)?.focus({ preventScroll: true })
    check.queueMarkup = markup
  }
  els.integrityQueue.hidden = !tasks.length
  const waiting = tasks.filter((task) => task.state === 'queued').length
  const running = tasks.some((task) => task.state === 'running')
  const text = [running ? '1 项校验中' : '', waiting ? `${waiting} 项排队` : ''].filter(Boolean).join(' · ')
  if (els.integrityQueueSummary.textContent !== text) els.integrityQueueSummary.textContent = text
  els.integrityQueueSummary.hidden = !text

  const action = $('[data-act="cloud-integrity"] > span', els.detailContent)
  if (action && state.detailRj) action.textContent = integrityActionLabel(state.detailRj)
}

function renderIntegrityTask(task) {
  const check = state.integrity
  const id = task?.id || ''
  const latestRecord = task?.record && check.tasks.find((entry) => entry.rj === task.rj && entry.record)?.record
  const repair = task?.record && task.record.taskId === latestRecord?.taskId ? integrityRepairButton(task.record) : ''
  if (check.repairMarkup !== repair) {
    check.repairMarkup = repair
    els.integrityPanelRepair.innerHTML = repair
    els.integrityPanelRepair.hidden = !repair
    els.integrityPanelRepair.dataset.rj = repair ? task.rj : ''
  }
  if (check.renderedId !== id) {
    check.renderedId = id
    check.renderedRows = 0
    check.firstMatch = null
    check.counts = {}
    els.integrityCount.textContent = ''
    els.integrityDetails.hidden = true
    els.integrityDetails.open = true
    els.integrityFiles.replaceChildren()
  }
  els.integrityProgress.hidden = !task
  if (!task) {
    setIntegrityStatus('idle', '还没有校验任务', '在作品详情里点击「云端校验」开始。')
    return
  }

  for (const { path, status, reason } of task.results) {
    check.counts[status] = (check.counts[status] || 0) + 1
    const row = appendIntegrityResult(path, status, reason, status === 'matched' ? null : check.firstMatch)
    if (status === 'matched' && !check.firstMatch) check.firstMatch = row
  }
  for (const path of task.extras) appendIntegrityResult(path, 'extra', '', check.firstMatch)
  check.counts.extra = (check.counts.extra || 0) + task.extras.length
  check.renderedRows += task.results.length + task.extras.length
  updateIntegrityCount(check)

  const status = (style, message, detail) => setIntegrityStatus(style, `${task.rj} · ${message}`, detail)
  if (task.state === 'queued') {
    els.integrityProgress.indeterminate = false
    els.integrityProgress.value = 0
    status('queued', integrityTaskLabel(task), '轮到后会自动开始')
  } else if (task.state === 'running') {
    const confirmed = Math.max(Number(task.confirmed ?? 0), Number(task.done ?? 0))
    const hashed = Math.max(Number(task.hashed ?? 0), confirmed)
    const remoteActive = Number(task.remoteActive ?? 0)
    els.integrityProgress.indeterminate = !task.total
    els.integrityProgress.value = task.total ? confirmed / task.total : 0
    const { type, bytesRead, bytesTotal } = task.event
    if (type === 'catalog') {
      status('running', '正在读取云端文件列表…')
    } else if (type === 'inventory') {
      status('running', '正在扫描本地文件', `${task.total} 个云端文件待比对`)
    } else {
      const hashLine = hashed < task.total
        ? `本地哈希 ${hashed} / ${task.total}${task.hashPath ? ` · ${task.hashPath}${bytesTotal ? ` (${Math.round(100 * bytesRead / bytesTotal)}%)` : ''}` : ''}`
        : `本地哈希 ${task.total} / ${task.total}（已完成）`
      const remoteLine = remoteActive > 0
        ? `云端确认 ${confirmed} / ${task.total} · ${remoteActive} 路并发${task.remotePath ? ` (${task.remotePath})` : ''}`
        : `云端确认 ${confirmed} / ${task.total}`
      status('running', `正在校验 ${confirmed} / ${task.total}`, `${hashLine}\n${remoteLine}`)
    }
  } else if (task.state === 'failed') {
    els.integrityProgress.indeterminate = false
    els.integrityProgress.value = task.total ? task.done / task.total : 0
    status('error', '校验中断', task.error)
  } else {
    els.integrityProgress.indeterminate = false
    els.integrityProgress.value = 1
    const { matched, missing, mismatch, unverified, extras } = task.record
    const errors = missing + mismatch + unverified
    if (errors) status('error', '校验未通过', `${errors} 个文件异常 · ${matched} 个一致`)
    else if (extras) status('warning', '云端文件一致', `${matched} 个文件通过 · ${extras} 个本地额外文件`)
    else status('success', '全部文件一致', `${matched} / ${task.total} 个文件通过云端校验`)
  }
}

function syncIntegrityHistory(tasks) {
  const recordsByWork = new Map()
  for (const { rj, record } of tasks) {
    if (!record) continue
    if (!recordsByWork.has(rj)) recordsByWork.set(rj, [])
    recordsByWork.get(rj).push(record)
  }
  for (const work of state.works) {
    const records = recordsByWork.get(work.rj)
    if (!records) continue
    const history = work.integrityHistory || []
    const known = new Map(history.map((row) => [row.taskId, row]))
    if (records.every((row) => known.has(row.taskId))) continue
    const recent = new Set(records.map((row) => row.taskId))
    work.integrityHistory = [
      ...records.map((row) => known.get(row.taskId) || row),
      ...history.filter((row) => !recent.has(row.taskId)),
    ].sort((a, b) => b.completedAt - a.completedAt)
    work.integrity = work.integrityHistory[0]
    updateWorkIntegrityBadge(work)
    updateDetailIntegrityHistory(work)
  }
}

async function loadIntegrityQueue() {
  const check = state.integrity
  if (!els.authGate.hidden) return
  if (check.loading) {
    check.reload = true
    return
  }
  clearTimeout(check.timer)
  check.loading = true
  const selectedId = check.selectedId
  const params = new URLSearchParams({
    id: selectedId, afterId: check.renderedId, after: check.renderedRows,
  })
  let delay = 5000
  try {
    const { tasks, detail } = await api(`/api/integrity?${params}`)
    if (!els.authGate.hidden) return
    check.tasks = tasks
    const active = tasks.some((task) => task.state === 'running' || task.state === 'queued')
    if (!check.initialized) {
      check.initialized = true
      const preference = sessionStorage.getItem('rj-integrity-panel')
      if (tasks.length && (preference === 'open' || (!preference && active))) setIntegrityPanelOpen(true, false)
    }
    syncIntegrityHistory(tasks)
    if (selectedId === check.selectedId) {
      if (selectedId && selectedId !== detail?.id) check.selectedId = ''
      renderIntegrityQueue(tasks, detail)
      renderIntegrityTask(detail)
    }
    if (active) delay = els.integrityPanel.hidden ? 2500 : 400
  } catch (error) {
    els.integrityQueueSummary.textContent = '校验进度连接中断，正在重试…'
    els.integrityQueueSummary.hidden = false
    if (!check.tasks.length) setIntegrityStatus('idle', '暂时无法读取校验队列', error.message)
  } finally {
    check.loading = false
    if (els.authGate.hidden) check.timer = window.setTimeout(loadIntegrityQueue, check.reload ? 0 : delay)
    check.reload = false
  }
}

async function verifyWork(work) {
  const check = state.integrity
  if (integrityUnavailable(work) || check.submitting.has(work.rj)) return
  const existing = pendingIntegrityTask(work.rj)
  setIntegrityPanelOpen(true)
  if (existing) {
    check.selectedId = existing.id
    loadIntegrityQueue()
    return
  }

  check.submitting.add(work.rj)
  try {
    const result = await api('/api/integrity', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rj: work.rj }),
    })
    check.selectedId = result.added ? '' : result.task.id
    if (result.waiting) snack(`${work.rj} 已加入校验队列`, { duration: 2000 })
    loadIntegrityQueue()
  } catch (error) {
    snack(`无法提交 ${work.rj} 的校验：${error.message}`, { duration: 3000 })
  } finally {
    check.submitting.delete(work.rj)
  }
}

async function repairIntegrity(rj, button) {
  if (button.disabled) return
  button.disabled = true
  try {
    const result = await api('/api/downloads', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rj, recordId: button.dataset.recordId }),
    })
    if (result.task) {
      els.detailDialog.hidden = true
      setIntegrityPanelOpen(false)
      state.downloadsPage = 1
      navigateView('downloads')
      snack(result.existing ? `${rj} 已有修复任务` : `${rj} 已提交 · ${result.task.fileCount} 个文件待修复`, { duration: 3000 })
    } else {
      snack('当前没有需要下载的文件，请重新校验确认', { duration: 3000 })
    }
  } catch (error) {
    snack(`无法自动修复：${error.message}`, { duration: 3600 })
  } finally {
    button.disabled = false
  }
}

function setDownloadQueryLoading(loading) {
  state.remoteQuerying = Boolean(loading)
  const button = els.downloadRjQuery
  if (!button) return
  button.disabled = state.remoteQuerying
  const icon = $('.query-icon', button)
  const spinner = $('.query-spinner', button)
  const label = $('.query-label', button)
  if (icon) icon.hidden = state.remoteQuerying
  if (spinner) spinner.hidden = !state.remoteQuerying
  if (label) label.textContent = state.remoteQuerying ? '查询中…' : '查询并下载'
}

async function queryRemoteDownload() {
  if (state.remoteQuerying) return
  const rj = normalizedRj(els.downloadRjField.value)
  if (!rj) {
    snack('请输入 6–8 位数字的 RJ 号', { duration: 2600 })
    els.downloadRjField.focus()
    return
  }
  els.downloadRjField.value = rj
  await openCloudDownload({ rj, name: rj })
}

async function openCloudDownload(work) {
  if (state.remoteQuerying) return
  if (state.auth && state.auth.local === false) {
    snack('云端下载只允许在运行服务的电脑上操作', { duration: 3000 })
    return
  }
  state.downloadWork = work
  state.remoteCatalog = null
  state.downloadSelection = new Set()
  setDownloadQueryLoading(true)
  try {
    const catalog = await api(`/api/remote/tracks?rj=${encodeURIComponent(work.rj)}`)
    const resolvedTitle = (catalog.title && catalog.title !== catalog.rj ? catalog.title : '')
      || work.meta?.title
      || (work.name && work.name !== catalog.rj ? work.name : '')
      || catalog.rj
    state.remoteCatalog = { ...catalog, title: resolvedTitle }
    state.downloadWork = { ...work, name: resolvedTitle }
    state.downloadSelection = new Set(catalog.files.map((file) => file.key))
    els.downloadDialogTitle.textContent = `创建下载任务 · ${catalog.rj}`
    if (els.downloadDialogWorkTitle) {
      const showTitle = resolvedTitle && resolvedTitle !== catalog.rj
      els.downloadDialogWorkTitle.hidden = !showTitle
      els.downloadDialogWorkTitle.textContent = showTitle ? resolvedTitle : ''
    }
    renderDownloadSelector()
    els.detailDialog.hidden = true
    if (!els.downloadDialog.open) els.downloadDialog.show()
  } catch (error) {
    snack(`读取失败：${error.message}`, { duration: 3600 })
  } finally {
    setDownloadQueryLoading(false)
  }
}

function renderDownloadSelector() {
  const catalog = state.remoteCatalog
  if (!catalog) return
  els.downloadExtFilters.innerHTML = catalog.extensions.map((item) => {
    const files = catalog.files.filter((file) => file.ext === item.ext)
    const selected = files.filter((file) => state.downloadSelection.has(file.key)).length
    const color = selected === files.length ? 'filled' : (selected ? 'tonal' : 'outlined')
    return `<md-button color="${color}" data-download-ext="${esc(item.ext)}">${esc(item.ext)} · ${selected}/${files.length}</md-button>`
  }).join('')

  let previousPath = null
  els.downloadFileTree.innerHTML = catalog.files.map((file) => {
    const path = file.path.join(' / ') || 'ROOT'
    const heading = path !== previousPath
      ? `<div class="download-path"><md-icon>folder</md-icon><span>${esc(path)}</span></div>`
      : ''
    previousPath = path
    return `${heading}<label class="download-file-row">
      <md-checkbox data-download-key="${esc(file.key)}" ${state.downloadSelection.has(file.key) ? 'checked' : ''}></md-checkbox>
      <md-icon>${['jpg', 'jpeg', 'png', 'webp'].includes(file.ext) ? 'image' : 'audio_file'}</md-icon>
      <span class="download-file-name" title="${esc(file.name)}">${esc(file.name)}</span>
      <span class="download-file-ext">${esc(file.ext)}</span>
      <span class="download-file-size">${fmtSize(file.size)}</span>
    </label>`
  }).join('')
  updateDownloadSelectionSummary()
}

function updateDownloadSelectionSummary() {
  const files = state.remoteCatalog?.files || []
  const selected = files.filter((file) => state.downloadSelection.has(file.key))
  const size = selected.reduce((sum, file) => sum + file.size, 0)
  els.downloadSelectionCount.textContent = `${selected.length} 已选，共 ${files.length} 个`
  els.downloadSelectionSize.textContent = size ? fmtSize(size) : '0 B'
  els.downloadCreate.disabled = selected.length === 0
  els.downloadSelectAll.checked = selected.length === files.length && files.length > 0
  els.downloadSelectAll.indeterminate = selected.length > 0 && selected.length < files.length
}

function toggleDownloadExtension(ext) {
  const files = (state.remoteCatalog?.files || []).filter((file) => file.ext === ext)
  const allSelected = files.every((file) => state.downloadSelection.has(file.key))
  files.forEach((file) => {
    if (allSelected) state.downloadSelection.delete(file.key)
    else state.downloadSelection.add(file.key)
  })
  renderDownloadSelector()
}

async function createDownloadTask() {
  const catalog = state.remoteCatalog
  const work = state.downloadWork
  if (!catalog || !work || !state.downloadSelection.size) return
  els.downloadCreate.disabled = true
  try {
    await api('/api/downloads', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        rj: catalog.rj,
        title: catalog.title || work.meta?.title || work.name || work.rj,
        selected: [...state.downloadSelection],
      }),
    })
    els.downloadDialog.close()
    snack('下载任务已创建', { duration: 1800 })
    state.downloadsPage = 1
    navigateView('downloads')
  } catch (error) {
    snack(`创建失败：${error.message}`, { duration: 3600 })
  } finally {
    els.downloadCreate.disabled = false
  }
}

/* ------------------------------------------------------------------
   Events
   ------------------------------------------------------------------ */

function bindEvents() {
  // A newly opened modal joins the browser top layer above earlier popovers.
  document.addEventListener('open', (event) => {
    if (event.target.localName !== 'md-dialog') return
    queueMicrotask(() => {
      const snackbar = $('md-snackbar[popover][open]')
      if (event.defaultPrevented || !snackbar) return
      snackbar.hidePopover()
      snackbar.showPopover()
    })
  }, true)

  els.authSubmit.addEventListener('click', pairDevice)
  els.authPin.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault()
      pairDevice()
    }
  })
  els.authPin.addEventListener('input', () => {
    const digits = String(els.authPin.value || '').replace(/\D/g, '').slice(0, 6)
    if (digits !== els.authPin.value) els.authPin.value = digits
    if (digits.length === 6 && !els.authSubmit.disabled) pairDevice()
  })
  els.scan.addEventListener('click', () => refresh({ rescan: true, announce: true }))
  $('#settings-trigger').addEventListener('click', openSettings)
  els.sleepTimerTrigger.addEventListener('click', () => {
    checkSleepTimer()
    els.sleepTimerPicker.value = sleepTimer.value
    els.sleepTimerPicker.view = 'hour'
    els.sleepTimerConfirm.disabled = false
    els.sleepTimerDialog.show()
  })
  els.sleepTimerPicker.addEventListener('input', () => {
    els.sleepTimerConfirm.disabled = els.sleepTimerPicker.value === '00:00'
  })
  els.sleepTimerConfirm.addEventListener('click', confirmSleepTimer)
  $('#sleep-timer-cancel').addEventListener('click', () => els.sleepTimerDialog.close())
  els.sleepTimerStop.addEventListener('click', () => {
    clearSleepTimer()
    els.sleepTimerDialog.close()
  })
  document.addEventListener('visibilitychange', checkSleepTimer)
  window.addEventListener('pageshow', checkSleepTimer)
  $('#search-trigger').addEventListener('click', () => els.search.focus())
  $('#downloads-trigger').addEventListener('click', () => navigateView('downloads'))
  $('#favorites-trigger')?.addEventListener('click', () => navigateView('favorites'))
  $('#downloads-back').addEventListener('click', () => navigateView('library'))
  $('#downloads-empty-back').addEventListener('click', () => navigateView('library'))
  $('#favorites-back')?.addEventListener('click', () => navigateView('library'))
  $('#favorites-empty-back')?.addEventListener('click', () => navigateView('library'))
  $('#favorites-refresh')?.addEventListener('click', () => loadFavorites())
  $('#downloads-refresh').addEventListener('click', () => loadDownloads())
  els.favoritesPrev?.addEventListener('click', () => {
    if (state.favoritesLoading || state.favoritesPage <= 1) return
    state.favoritesPage -= 1
    loadFavorites()
  })
  els.favoritesNext?.addEventListener('click', () => {
    const pages = state.favoritesPagination?.pages || 1
    if (state.favoritesLoading || state.favoritesPage >= pages) return
    state.favoritesPage += 1
    loadFavorites()
  })
  els.downloadsPrev?.addEventListener('click', () => {
    if (state.downloadsLoading || state.downloadsPage <= 1) return
    state.downloadsPage -= 1
    loadDownloads()
  })
  els.downloadsNext?.addEventListener('click', () => {
    const pages = state.downloadsPagination?.pages || 1
    if (state.downloadsLoading || state.downloadsPage >= pages) return
    state.downloadsPage += 1
    loadDownloads()
  })
  els.downloadsResumeAll?.addEventListener('click', () => controlAllDownloads('resume_all'))
  els.downloadsPauseAll?.addEventListener('click', () => controlAllDownloads('pause_all'))
  els.integrityTrigger.addEventListener('click', () => {
    setIntegrityPanelOpen(els.integrityPanel.hidden)
    if (!els.integrityPanel.hidden) loadIntegrityQueue()
  })
  els.integrityQueue.addEventListener('click', (event) => {
    const button = event.target.closest('[data-task-id]')
    if (!button) return
    state.integrity.selectedId = button.dataset.taskId
    loadIntegrityQueue()
  })
  els.integrityPanelRepair.addEventListener('click', (event) => {
    const button = event.target.closest('[data-act="integrity-repair"]')
    if (button) repairIntegrity(els.integrityPanelRepair.dataset.rj, button)
  })
  $('#integrity-close').addEventListener('click', () => {
    setIntegrityPanelOpen(false)
    const action = $('[data-act="cloud-integrity"]:not([disabled])', els.detailContent)
    if (!els.detailDialog.hidden && action) action.focus()
    else els.integrityTrigger.focus()
  })
  els.downloadRjQuery.addEventListener('click', queryRemoteDownload)
  els.downloadRjField.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault()
      queryRemoteDownload()
    }
  })
  els.downloadRjField.addEventListener('input', () => {
    const raw = String(els.downloadRjField.value || '').toUpperCase()
    const cleaned = raw.replace(/[^RJ0-9\s_-]/g, '').slice(0, 12)
    if (cleaned !== raw) els.downloadRjField.value = cleaned
  })

  els.downloadTaskList.addEventListener('click', (event) => {
    const button = event.target.closest('[data-download-action]')
    const card = event.target.closest('[data-task-id]')
    if (!button || !card) return
    controlDownload(card.dataset.taskId, button.dataset.downloadAction)
  })
  els.downloadTaskList.addEventListener('toggle', (event) => {
    const details = event.target
    if (!(details instanceof HTMLDetailsElement) || !details.open) return
    const task = state.downloads.find((item) => item.id === details.closest('.download-task')?.dataset.taskId)
    if (task) renderDownloadFiles(details, task)
  }, true)

  els.detailContent.addEventListener('toggle', (event) => {
    const details = event.target
    if (details instanceof HTMLDetailsElement && details.open && details.dataset.recordKey) loadIntegrityHistoryFiles(details)
  }, true)

  els.downloadExtFilters.addEventListener('click', (event) => {
    const button = event.target.closest('[data-download-ext]')
    if (button) toggleDownloadExtension(button.dataset.downloadExt)
  })

  els.downloadFileTree.addEventListener('change', (event) => {
    const checkbox = event.target.closest('md-checkbox[data-download-key]')
    if (!checkbox) return
    if (checkbox.checked) state.downloadSelection.add(checkbox.dataset.downloadKey)
    else state.downloadSelection.delete(checkbox.dataset.downloadKey)
    renderDownloadSelector()
  })

  els.downloadSelectAll.addEventListener('change', () => {
    const files = state.remoteCatalog?.files || []
    state.downloadSelection = els.downloadSelectAll.checked
      ? new Set(files.map((file) => file.key))
      : new Set()
    renderDownloadSelector()
  })
  $('#download-cancel').addEventListener('click', () => els.downloadDialog.close())
  els.downloadCreate.addEventListener('click', createDownloadTask)

  $('#theme-toggle').addEventListener('click', () => {
    const next = THEMES[currentTheme()].next
    setTheme(next)
    snack(`已切换到${THEMES[currentTheme()].label}主题`, { duration: 1600 })
  })

  els.themeSelect?.addEventListener('change', () => {
    setTheme(els.themeSelect.value)
    snack(`已切换到${THEMES[currentTheme()].label}主题`, { duration: 1600 })
  })

  els.search.addEventListener('input', debounce(() => {
    state.query = els.search.value
    state.page = 1
    refresh()
  }, 130))

  els.sort.addEventListener('change', () => {
    state.sort = els.sort.value
    state.page = 1
    localStorage.setItem('rj-sort', state.sort)
    refresh()
  })

  els.circle.addEventListener('change', () => {
    state.circle = els.circle.value
    state.page = 1
    refresh()
  })

  els.tag.addEventListener('change', () => {
    state.tag = els.tag.value
    state.page = 1
    refresh()
  })

  const goToPage = async (value) => {
    const pages = state.pagination?.pages || 1
    const target = Math.max(1, Math.min(pages, parseInt(value, 10) || 1))
    if (target === state.page) {
      els.pagerInput.value = String(state.page)
      return
    }
    state.page = target
    await refresh()
    document.getElementById('collection')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  const turnPage = (delta) => goToPage(state.page + delta)
  els.pagerPrev.addEventListener('click', () => turnPage(-1))
  els.pagerNext.addEventListener('click', () => turnPage(1))
  els.pagerFirst.addEventListener('click', () => goToPage(1))
  els.pagerLast.addEventListener('click', () => goToPage(state.pagination?.pages || 1))
  els.pagerGo.addEventListener('click', () => goToPage(els.pagerInput.value))
  els.pagerInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault()
      goToPage(els.pagerInput.value)
    }
  })
  els.pagerInput.addEventListener('input', () => {
    const digits = String(els.pagerInput.value || '').replace(/\D/g, '').slice(0, 4)
    if (digits !== els.pagerInput.value) els.pagerInput.value = digits
  })

  els.blur.addEventListener('change', () => {
    state.blur = els.blur.selected
    localStorage.setItem('rj-blur', state.blur ? '1' : '0')
    document.body.classList.toggle('mask-r18', state.blur)
  })

  els.grid.addEventListener('click', (event) => {
    const retry = event.target.closest('[data-retry]')
    if (retry) {
      event.stopPropagation()
      const rj = retry.dataset.retry
      const work = state.works.find((item) => item.rj === rj)
      if (work) {
        work.error = null
        work.needsFetch = true
      }
      render()
      fetchOne(rj, true).then(() => {
        const latest = state.works.find((item) => item.rj === rj)
        snack(latest?.meta ? '资料已补全' : (latest?.error || '获取失败'), { duration: 2200 })
      })
      return
    }
    const card = event.target.closest('.work-card')
    if (card) openDetail(card.dataset.rj)
  })

  els.grid.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return
    if (event.target.closest('button')) return
    const card = event.target.closest('.work-card')
    if (!card) return
    event.preventDefault()
    openDetail(card.dataset.rj)
  })

  els.empty.addEventListener('click', (event) => {
    const action = event.target.closest('[data-empty]')?.dataset.empty
    if (!action) return
    if (action === 'settings') openSettings()
    if (action === 'retry') refresh({ rescan: true })
    if (action === 'scan') refresh({ rescan: true, announce: true })
    if (action === 'clear') {
      state.query = ''
      state.circle = 'all'
      state.tag = 'all'
      state.page = 1
      els.search.value = ''
      refresh()
    }
  })

  els.detailDialog.addEventListener('click', (event) => {
    if (event.target.closest('#detail-close-top')) {
      els.detailDialog.hidden = true
      return
    }
    const tagChip = event.target.closest('.tag[data-tag]')
    if (tagChip) {
      const name = tagChip.dataset.tag
      els.detailDialog.hidden = true
      state.query = ''
      state.circle = 'all'
      state.tag = name
      state.page = 1
      els.search.value = ''
      els.circle.value = 'all'
      let option = [...els.tag.querySelectorAll('md-select-option')]
        .find((item) => item.value === name)
      if (!option) {
        option = document.createElement('md-select-option')
        option.value = name
        option.displayText = name
        option.innerHTML = `<div slot="headline">${esc(name)}</div>`
        els.tag.append(option)
      }
      els.tag.selectItem(option)
      refresh()
      return
    }
    const actionButton = event.target.closest('[data-act]')
    const action = actionButton?.dataset.act
    if (!action) return
    const work = state.works.find((item) => item.rj === state.detailRj)
    if (!work) return

    if (action === 'close') {
      els.detailDialog.hidden = true
    } else if (action === 'copy') {
      copyText(work.rj)
      snack(`已复制 ${work.rj}`, { duration: 1600 })
    } else if (action === 'copy-path') {
      const targetPath = actionButton.dataset.path || ''
      if (targetPath) {
        copyText(targetPath)
        snack('已复制路径', { duration: 1600 })
      }
    } else if (action === 'reveal') {
      reveal(work.rj)
    } else if (action === 'reveal-path') {
      reveal(work.rj, actionButton.dataset.path || '')
    } else if (action === 'files') {
      openFiles(work.rj)
    } else if (action === 'cloud-integrity') {
      verifyWork(work)
    } else if (action === 'integrity-repair') {
      repairIntegrity(work.rj, actionButton)
    } else if (action === 'refresh' || action === 'fetch') {
      refreshDetail(work.rj)
    }
  })

  const handleFileBrowserClick = (event) => {
    const favBtn = event.target.closest('.file-fav')
    if (favBtn) {
      event.stopPropagation()
      toggleFavorite(favBtn.dataset.favRj, favBtn.dataset.favPath, favBtn.dataset.favName)
      return
    }
    const crumb = event.target.closest('.crumb')
    if (crumb) {
      loadFiles(state.files?.rj, crumb.dataset.path || '')
      return
    }
    const row = event.target.closest('.file-row')
    if (!row || row.matches('a[href]') || !state.files) return
    if (row.dataset.kind === 'folder') {
      loadFiles(state.files.rj, row.dataset.path)
      return
    }
    if (row.dataset.kind === 'audio') {
      const tracks = state.files.entries.filter((entry) => entry.kind === 'audio')
      const track = tracks.find((entry) => entry.path === row.dataset.path)
      const work = state.works.find((item) => item.rj === state.files.rj)
      if (track && work) openPlayer(work, track, tracks)
      return
    }
    snack('这个文件不是音频，暂不支持预览', { duration: 2200 })
  }

  const handleFileBrowserKeydown = (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return
    if (event.target.closest('md-icon-button, button, a[href]')) return
    const row = event.target.closest('.file-row')
    if (!row) return
    event.preventDefault()
    row.click()
  }

  els.detailDialog.addEventListener('click', handleFileBrowserClick)
  els.detailDialog.addEventListener('keydown', handleFileBrowserKeydown)

  els.filesDialog.addEventListener('click', (event) => {
    if (event.target.closest('#files-close-top')) {
      els.filesDialog.hidden = true
      return
    }
    handleFileBrowserClick(event)
  })
  els.filesDialog.addEventListener('keydown', handleFileBrowserKeydown)

  els.favoritesList?.addEventListener('click', (event) => {
    const favBtn = event.target.closest('.fav-track-remove')
    if (favBtn) {
      event.stopPropagation()
      toggleFavorite(favBtn.dataset.favRj, favBtn.dataset.favPath, favBtn.dataset.favName)
      return
    }
    const openWorkBtn = event.target.closest('[data-fav-open-work]')
    if (openWorkBtn) {
      openWorkFromFavorites(openWorkBtn.dataset.favOpenWork)
      return
    }
    const playBtn = event.target.closest('.fav-track-play')
    const row = event.target.closest('.fav-track-row')
    if (!playBtn || !row || playBtn.disabled) return
    const rj = row.dataset.favPlayRj
    const path = row.dataset.favPlayPath
    const work = (state.favoriteWorks || []).find((item) => item.rj === rj)
    const playable = (work?.tracks || []).filter((item) => item.exists)
    const track = playable.find((item) => item.path === path)
    if (work && track) openPlayer(work, track, playable)
  })

  els.playerFavorite?.addEventListener('click', toggleCurrentTrackFavorite)
  els.miniFavorite?.addEventListener('click', (event) => {
    event.stopPropagation()
    toggleCurrentTrackFavorite()
  })

  els.filesBack.addEventListener('click', () => {
    if (state.files?.path) loadFiles(state.files.rj, state.files.parent || '')
  })

  els.playerPlay.addEventListener('click', togglePlay)
  els.playerPrev.addEventListener('click', () => playerStep(-1))
  els.playerNext.addEventListener('click', () => playerStep(1))
  const skipAudio = (seconds) => {
    const duration = els.audio.duration
    if (!Number.isFinite(duration)) return
    els.audio.currentTime = Math.max(0, Math.min(duration, els.audio.currentTime + seconds))
    updateProgressFromAudio()
  }
  els.playerBack5.addEventListener('click', () => skipAudio(-5))
  els.playerForward5.addEventListener('click', () => skipAudio(5))
  window.addEventListener('resize', () => {
    if (state.player) updatePlayerWorkMarquee()
    fitPlayerCover()
  })
  els.playerCover.addEventListener('load', fitPlayerCover)
  els.playerMuteLeft?.addEventListener('click', () => setChannelMode('left'))
  els.playerMuteRight?.addEventListener('click', () => setChannelMode('right'))
  els.playerClose.addEventListener('click', () => collapsePlayer())
  $('#player-browse').addEventListener('click', () => {
    const rj = state.player?.work.rj
    const path = state.files?.path || ''
    collapsePlayer(true)
    if (rj) openFiles(rj, path)
  })

  els.playerDialog.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return
    event.preventDefault()
    collapsePlayer()
  })

  els.miniPlay.addEventListener('click', togglePlay)
  $('#mini-expand').addEventListener('click', expandPlayer)
  $('#mini-open').addEventListener('click', expandPlayer)

  for (const button of els.subtitleButtons) {
    button.addEventListener('click', () => els.subtitleDialog.show())
  }
  $('#subtitle-close').addEventListener('click', () => els.subtitleDialog.close())
  els.subtitleTrack.addEventListener('change', () => {
    subtitles.mode = els.subtitleTrack.value
    localStorage.setItem('rj-subtitles', subtitles.mode === 'off' ? 'off' : 'auto')
    loadSelectedSubtitle()
  })

  els.audio.addEventListener('loadedmetadata', updateProgressFromAudio)
  els.audio.addEventListener('durationchange', updateProgressFromAudio)
  els.audio.addEventListener('timeupdate', updateProgressFromAudio)
  els.audio.addEventListener('timeupdate', checkSleepTimer)
  els.audio.addEventListener('seeking', syncPlayerSubtitle)
  els.audio.addEventListener('play', () => {
    if (checkSleepTimer()) return
    sleepTimer.expired = false
    resumeAudioChannelGraph()
    updatePlayButton()
  })
  els.audio.addEventListener('pause', updatePlayButton)
  els.audio.addEventListener('ended', () => {
    if (!checkSleepTimer() && !sleepTimer.expired) playerStep(1)
  })
  els.audio.addEventListener('error', () => {
    if (els.audio.getAttribute('src')) snack('无法播放这个音频，浏览器可能不支持该格式', { duration: 3000 })
  })

  els.playerSeek.addEventListener('pointerdown', (event) => {
    els.playerSeek.setPointerCapture?.(event.pointerId)
    seekAt(event.clientX)
  })
  els.playerSeek.addEventListener('pointermove', (event) => {
    if (els.playerSeek.hasPointerCapture?.(event.pointerId)) seekAt(event.clientX)
  })
  els.playerSeek.addEventListener('keydown', (event) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    els.audio.currentTime = Math.max(
      0,
      Math.min(els.audio.duration || 0, els.audio.currentTime + (event.key === 'ArrowRight' ? 5 : -5)),
    )
    updateProgressFromAudio()
  })

  $('#settings-close').addEventListener('click', () => els.settingsDialog.close())

  $('#settings-save-scan').addEventListener('click', async () => {
    try {
      await saveSettings()
      snack('目录设置已保存，正在扫描…', { duration: 1800 })
      await refresh({ rescan: true, announce: true })
    } catch (error) {
      snack(error.message, { duration: 2800 })
    }
  })

  $('#settings-save-proxy').addEventListener('click', async () => {
    try {
      await saveSettings()
      snack('代理设置已保存', { duration: 1800 })
    } catch (error) {
      els.testResult.hidden = false
      els.testResult.textContent = error.message
      els.testResult.className = 'err'
    }
  })

  const saveScanOption = async () => {
    try {
      await saveSettings()
      snack('扫描选项已保存', { duration: 1500 })
    } catch (error) {
      snack(error.message, { duration: 2600 })
    }
  }
  els.nestedSwitch.addEventListener('change', saveScanOption)
  els.sizesSwitch.addEventListener('change', saveScanOption)

  els.proxyMode.addEventListener('change', toggleProxyUrl)
  els.downloadProxyMode.addEventListener('change', toggleProxyUrl)
  $('#settings-save-concurrency')?.addEventListener('click', async () => {
    try {
      await saveConcurrencySettings()
      snack(
        `已保存并发设置：单文件 ${state.config.download_file_concurrency} 路、总并发 ${state.config.download_concurrency} 路（立即生效）`,
        { duration: 2200 },
      )
    } catch (error) {
      snack(error.message, { duration: 2800 })
    }
  })

  els.pairingRefresh.addEventListener('click', async () => {
    try {
      const data = await api('/api/auth/pin', { method: 'POST' })
      els.pairingCode.textContent = data.pin
      els.pairingHint.textContent = '新配对码已生成，在要配对的设备上输入。'
    } catch (error) {
      snack(error.message, { duration: 2200 })
    }
  })

  els.deviceList.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-revoke-device]')
    if (!button) return
    try {
      await api('/api/auth/revoke', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: button.dataset.revokeDevice }),
      })
      snack('设备已移除', { duration: 1800 })
      loadDeviceList()
    } catch (error) {
      snack(error.message, { duration: 2200 })
    }
  })

  els.logoutDevice.addEventListener('click', async () => {
    try {
      await api('/api/auth/logout', { method: 'POST' })
      els.settingsDialog.close()
      const auth = await checkAuth()
      if (auth && !auth.paired) showAuthGate()
    } catch (error) {
      snack(error.message, { duration: 2200 })
    }
  })

  $('#test-connection').addEventListener('click', async () => {
    els.testResult.hidden = false
    els.testResult.textContent = '正在测试 API/校验与下载链路…'
    els.testResult.className = ''
    try {
      await saveSettings()
      const result = await api('/api/test')
      if (result.api && result.download) {
        const formatLine = (label, item) => {
          const status = item.ok ? `正常 ${item.ms} ms` : `失败：${item.error}`
          const route = item.route?.summary ? ` · ${item.route.summary}` : ''
          return `<span class="test-route-line ${item.ok ? 'ok' : 'err'}"><strong>${esc(label)}</strong><span>${esc(status + route)}</span></span>`
        }
        els.testResult.innerHTML = `${formatLine('API/校验', result.api)}${formatLine('文件下载', result.download)}`
        els.testResult.className = result.ok ? 'ok' : 'err'
      } else if (result.ok) {
        els.testResult.textContent = `连接正常 · ${result.ms} ms`
        els.testResult.className = 'ok'
      } else {
        els.testResult.textContent = result.error
        els.testResult.className = 'err'
      }
    } catch (error) {
      els.testResult.textContent = error.message
      els.testResult.className = 'err'
    }
  })

  $('#open-data').addEventListener('click', () => revealTarget('data'))

  document.addEventListener('keydown', (event) => {
    const tag = document.activeElement?.tagName
    const typing = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT'
    if (event.key === '/' && !typing && els.detailDialog.hidden && !els.settingsDialog.open) {
      event.preventDefault()
      els.search.focus()
    }
    if (event.key === 'Escape' && document.activeElement === els.search) {
      els.search.value = ''
      state.query = ''
      state.page = 1
      refresh()
    }
  })

  document.addEventListener('load', (event) => {
    const img = event.target
    if (img instanceof HTMLImageElement && img.classList.contains('work-cover')) {
      img.classList.add('is-loaded')
    }
  }, true)

  document.addEventListener('error', (event) => {
    const img = event.target
    if (!(img instanceof HTMLImageElement)) return
    if (img.classList.contains('work-cover')) img.remove()
    if (img.closest('.detail-media')) img.remove()
  }, true)
}

function handleHash() {
  const hash = decodeURIComponent(window.location.hash.replace(/^#/, '')).trim()
  if (/^RJ\d{6,8}$/i.test(hash)) {
    const rj = hash.toUpperCase()
    if (state.works.some((work) => work.rj === rj)) openDetail(rj)
  } else if (hash.toLowerCase() === 'settings') {
    openSettings()
  }
}

/* ------------------------------------------------------------------
   Misc
   ------------------------------------------------------------------ */

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const area = document.createElement('textarea')
    area.value = text
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    try {
      document.execCommand('copy')
    } finally {
      area.remove()
    }
  }
}

async function reveal(rj, path = '') {
  try {
    await api('/api/reveal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(path ? { rj, path } : { rj }),
    })
  } catch (error) {
    snack(error.message, { duration: 2400 })
  }
}

async function revealTarget(target) {
  try {
    await api('/api/reveal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ target }),
    })
  } catch (error) {
    snack(error.message, { duration: 2400 })
  }
}
