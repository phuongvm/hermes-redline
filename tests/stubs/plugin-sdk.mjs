// Stand-ins for the Desktop plugin SDK surface desktop/plugin.js imports. Components are element
// types only (nothing renders them); host and useQuery are wired so the pane's render path runs.
const query_results = new Map()
const query_states = new Map()

export function __setQueryResult(key, value) {
  query_results.set(key, value)
}

export function __setQueryState(key, state) {
  if (state == null) query_states.delete(key)
  else query_states.set(key, state)
}

export function __reset() {
  query_results.clear()
  query_states.clear()
  host.workspaces.length = 0
  host.submissions.length = 0
  host.errors.length = 0
  host.queries.length = 0
  host.queryKeys.length = 0
  host.workspace = null
  visibility.set(false)
  host.state.activeSessionId.set('')
  host.state.connectionId.set('local')
  host.state.profile.set('default')
  if (host.state.gatewayProfile) host.state.gatewayProfile.set('default')
  __focus(null, { connectionId: 'local', profile: 'default' }, 'test-session')
  host.submitResult = true
}

export const STATUSBAR_AREAS = { right: 'statusbar.right' }
export const ROUTES_AREA = 'routes'
export const SIDEBAR_NAV_AREA = 'sidebar.nav'
export const TRANSCRIPT_DIRECTIVE_AREA = 'transcript.directive'

export const Badge = function Badge() {}
export const Button = function Button() {}
export const Codicon = function Codicon() {}
export const Input = function Input() {}
export const MessageTextContent = function MessageTextContent() {}
export const Textarea = function Textarea() {}

export function atom(value) {
  const listeners = new Set()
  return {
    get: () => value,
    set(next) { value = next; listeners.forEach((listen) => listen(next)) },
    listen(fn) { listeners.add(fn); return () => listeners.delete(fn) },
  }
}
export const queryClient = {
  setQueryData: (key, data) => query_results.set(JSON.stringify(key), data),
  invalidateQueries() {},
}
export const useValue = (state) => (state && typeof state.get === 'function' ? state.get() : 0)
export const useQuery = (options) => {
  host.queries.push(options)
  const { queryKey } = options
  host.queryKeys.push(queryKey)
  const exactKey = JSON.stringify(queryKey)
  if (query_states.has(exactKey)) return query_states.get(exactKey)
  if (query_states.has(queryKey[0])) return query_states.get(queryKey[0])
  return {
    data: query_results.get(exactKey) ?? query_results.get(queryKey[0]),
    isPending: false,
    isError: false,
    error: null,
  }
}

const visibility = atom(false)
export function __focus(id, owner = { connectionId: 'local', profile: 'default' }, runtime = id) {
  host.state.focusedSessionId.set(runtime)
  host.state.focusedStoredSessionId.set(id)
  host.state.focusedSessionOwner.set(owner)
}

export const host = {
  workspaces: [],
  submissions: [],
  errors: [],
  queries: [],
  queryKeys: [],
  workspace: null,
  submitResult: true,
  get focusedSessionId() { return host.state.focusedSessionId.get() },
  set focusedSessionId(val) { host.state.focusedSessionId.set(val) },
  get focusedStoredSessionId() { return host.state.focusedStoredSessionId.get() },
  set focusedStoredSessionId(val) { host.state.focusedStoredSessionId.set(val) },
  get activeSessionId() { return host.state.activeSessionId.get() },
  set activeSessionId(val) { host.state.activeSessionId.set(val) },
  notify() {},
  notifyError(message) { host.errors.push(message) },
  composer: { submit: (sessionId, message) => {
    host.submissions.push({ sessionId, message })
    return host.submitResult
  } },
  state: {
    focusedSessionId: atom(null),
    focusedStoredSessionId: atom(null),
    activeSessionId: atom(''),
    focusedSessionOwner: atom(null),
    gatewayProfile: atom('default'),
    connectionId: atom('local'),
    profile: atom('default'),
  },
  paneVisibility: () => visibility,
  revealPane: () => visibility.set(true),
  openWorkspace(_id, options) {
    const close = () => {
      host.workspace = null // The real disposer removes by pane ID, even if called stale.
      visibility.set(false)
      options.onClose?.()
    }
    host.workspaces.push(options)
    host.workspace = { ...options, close }
    visibility.set(true)
    return close
  },
}
