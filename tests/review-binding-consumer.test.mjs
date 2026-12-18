import assert from 'node:assert/strict'
import { test } from 'node:test'

import { find, loadPlugin } from './load-plugin.mjs'
import * as react from './stubs/react.mjs'
import * as sdk from './stubs/plugin-sdk.mjs'

const DOC_A = '# Doc A\n\nAlpha paragraph.\n'
const SHARED_FILE = 'O:\\workspaces\\docs\\shared-plan.md'
const SECOND_FILE = 'O:\\workspaces\\specs\\arch.md'

function makeOrigin(tag) {
  return Object.freeze({ __testOrigin: tag })
}

function makeVerifiedSnapshot({
  authorityIncarnation = 'inc:local:native:0',
  connectionId = 'local',
  profile = 'alpha',
  displayedProfile = profile,
  canonicalSessionId = 'shared-chat',
  surfaceKind = 'primary',
  surfaceId = 'surf-1',
  revision = 'rbv:1',
  onRest = async () => ({}),
  onSubmit = () => true,
} = {}) {
  const identity = Object.freeze({
    authorityIncarnation,
    connectionId,
    profile,
    displayedProfile,
    canonicalSessionId,
    surfaceKind,
    surfaceId,
  })
  return {
    status: 'verified',
    identity,
    revision,
    rest: (path, opts) => onRest(path, opts, identity, revision),
    submit: (text) => onSubmit(text, identity, revision),
  }
}

async function setupOptionB({
  focusedInitial,
  origins = new Map(),
  legacyStorageSeed = {},
} = {}) {
  sdk.__reset()
  react.__reset()
  globalThis.document ??= { createElement: () => ({ remove() {} }), head: { appendChild() {} } }

  const storageMap = new Map(Object.entries(legacyStorageSeed))
  const storageWrites = []
  const storageDeletes = []
  const legacyRestCalls = []
  const stops = []
  let entries = []

  const $focused = sdk.atom(
    focusedInitial ?? { status: 'unavailable', reason: 'no-focused-session', revision: 'rbv:0' },
  )
  const originAtoms = new Map()
  for (const [origin, snap] of origins.entries()) {
    originAtoms.set(origin, sdk.atom(snap))
  }

  const reviewBinding = {
    observe(origin) {
      if (!origin || !originAtoms.has(origin)) {
        return sdk.atom({ status: 'unavailable', reason: 'invalid-origin', revision: 'rbv:invalid' })
      }
      return originAtoms.get(origin)
    },
    observeFocused() {
      return $focused
    },
  }

  const plugin = await loadPlugin()
  const ctx = {
    reviewBinding,
    rest: async (...args) => {
      legacyRestCalls.push(args)
      return {}
    },
    storage: {
      get: (k) => storageMap.get(k),
      set: (k, v) => {
        storageWrites.push([k, v])
        storageMap.set(k, v)
      },
      delete: (k) => {
        storageDeletes.push(k)
        storageMap.delete(k)
      },
    },
    onDispose(fn) {
      stops.push(fn)
    },
    registerMany(next) {
      entries = next
    },
  }

  plugin.default.register(ctx)
  const byId = (id) => entries.find((e) => e.id === id)

  let cardKey
  const renderCardPane = () => {
    const root = sdk.host.workspace?.render()
    const pane = root?.type(root.props)
    if (pane?.key !== cardKey) react.__reset()
    cardKey = pane?.key
    if (!pane) return null
    react.__beginRender()
    return pane.type(pane.props)
  }

  const renderStandalonePane = () => {
    const page = byId('page').render()
    react.__beginRender()
    return page.type(page.props)
  }

  const renderChip = () => {
    const chip = byId('chip').render()
    return chip.type(chip.props)
  }

  return {
    plugin,
    ctx,
    byId,
    $focused,
    originAtoms,
    storageMap,
    storageWrites,
    storageDeletes,
    legacyRestCalls,
    renderCardPane,
    renderStandalonePane,
    renderChip,
    dispose: () => stops.forEach((fn) => fn()),
  }
}

const sendButton = (tree) =>
  find(tree, (n) => n.type === sdk.Button && String(n.props.children).startsWith('Send '))[0]
const markerButtons = (tree) =>
  find(tree, (n) => typeof n.props?.className === 'string' && n.props.className.startsWith('rl-marker'))
const draftCard = (tree) => find(tree, (n) => n.props?.a?.draft)[0]?.props

test('Option B card render is inert (zero storage/bundle writes, legacy bare-ID storage ignored) and card click requires valid observe(origin)', async () => {
  const validOrigin = makeOrigin('card-alpha')
  const boundRest = []
  const boundSubmits = []

  const snapAlpha = makeVerifiedSnapshot({
    profile: 'alpha',
    canonicalSessionId: 'shared-chat',
    revision: 'rbv:10',
    onRest: async (path, opts) => {
      boundRest.push([path, opts])
      if (path.startsWith('/doc')) return { content: DOC_A, mtimeNs: 1 }
      if (path.startsWith('/annotations') && (!opts || opts.method !== 'POST')) {
        return {
          items: [{ id: 'a1', kind: 'comment', block: 1, quote: 'Alpha paragraph.', note: 'Fix this', status: 'open' }],
          mtimeNs: 1,
        }
      }
      return { mtimeNs: 2 }
    },
    onSubmit: (text, identity) => {
      boundSubmits.push({ text, identity })
      return true
    },
  })

  const h = await setupOptionB({
    focusedInitial: snapAlpha,
    origins: new Map([[validOrigin, snapAlpha]]),
    legacyStorageSeed: {
      'session-files:shared-chat': ['O:\\workspaces\\legacy-leak.md'],
    },
  })

  // 1. Unclicked directive render performs zero storage writes and zero in-memory bundle mutations.
  const directive = h.byId('directive')
  const unclickedTree = directive.data.render({
    attrs: { file: SHARED_FILE, file_1: SECOND_FILE },
    sessionId: 'shared-chat',
    origin: validOrigin,
  })
  assert.equal(h.storageWrites.length, 0)
  assert.equal(h.storageDeletes.length, 0)
  assert.equal(h.plugin.internals.SESSION_BUNDLES.has('shared-chat'), false)

  // Legacy bare-ID storage is neither deleted nor hydrated into Option B standalone/chip views.
  sdk.__setQueryResult('redline:recent', { items: [] })
  assert.equal(h.renderChip(), null)
  assert.equal(h.storageMap.has('session-files:shared-chat'), true)

  // 2. Card without valid origin (forged/missing) fails closed even if sessionId matches focused session!
  const forgedCard = directive.data.render({
    attrs: { file: SHARED_FILE },
    sessionId: 'shared-chat',
    origin: { forged: true },
  })
  find(forgedCard, (n) => n.type === sdk.Button)[0].props.onClick()
  assert.equal(sdk.host.workspace, null, 'forged origin must never fall back to observeFocused()')
  assert.equal(boundRest.length, 0)

  // 3. Valid origin click opens card review, routes reads/saves through snapshot.rest and sends through snapshot.submit.
  sdk.__setQueryResult('redline:doc', { content: DOC_A, mtimeNs: 1 })
  sdk.__setQueryResult('redline:ann', {
    items: [{ id: 'a1', kind: 'comment', block: 1, quote: 'Alpha paragraph.', note: 'Fix this', status: 'open' }],
    mtimeNs: 1,
  })
  find(unclickedTree, (n) => n.type === sdk.Button)[0].props.onClick()
  assert.ok(sdk.host.workspace, 'valid origin opens workspace')

  const tree = h.renderCardPane()
  assert.ok(tree)
  // Legacy bare-ID file must not leak into the verified Option B bundle.
  const tabTitles = find(tree, (n) => typeof n.props?.className === 'string' && n.props.className.startsWith('rl-tab')).map(
    (n) => n.props.title,
  )
  assert.equal(tabTitles.includes('O:\\workspaces\\legacy-leak.md'), false)

  await sendButton(tree).props.onClick()
  assert.equal(boundSubmits.length, 1)
  assert.equal(boundSubmits[0].identity.profile, 'alpha')
  assert.equal(sdk.host.submissions.length, 0, 'Option B uses snapshot.submit, never legacy host.composer.submit')
  assert.equal(h.legacyRestCalls.length, 0, 'Option B uses snapshot.rest, never ambient ctx.rest')
  assert.equal(boundRest.at(-1)[0], '/annotations')
  assert.equal(boundRest.at(-1)[1].body.sessionId, 'shared-chat')

  h.dispose()
})

test('Option B isolates drafts, query keys, and sends across two namespaces sharing the same sessionId and physical file, and skips archive fallback on revocation', async () => {
  const originAlpha = makeOrigin('ns-alpha')
  const originBeta = makeOrigin('ns-beta')
  const draftItem = { id: 'd1', kind: 'comment', block: 1, quote: 'Alpha paragraph.', note: '', status: 'open', draft: true }

  const snapAlpha1 = makeVerifiedSnapshot({
    authorityIncarnation: 'inc:local:native:0',
    connectionId: 'local',
    profile: 'alpha',
    canonicalSessionId: 'same-session-id',
    revision: 'rbv:21',
  })
  const snapBeta1 = makeVerifiedSnapshot({
    authorityIncarnation: 'inc:local:native:0',
    connectionId: 'local',
    profile: 'beta',
    canonicalSessionId: 'same-session-id',
    revision: 'rbv:22',
    surfaceKind: 'tile',
    surfaceId: 'surf-tile',
  })

  const h = await setupOptionB({
    origins: new Map([
      [originAlpha, snapAlpha1],
      [originBeta, { status: 'unavailable', reason: 'surface-unfocused', revision: 'rbv:20' }],
    ]),
  })

  sdk.__setQueryResult('redline:doc', { content: DOC_A, mtimeNs: 1 })
  sdk.__setQueryResult('redline:ann', { items: [draftItem], mtimeNs: 1 })

  const directive = h.byId('directive')
  const btnAlpha = find(
    directive.data.render({ attrs: { file: SHARED_FILE }, sessionId: 'same-session-id', origin: originAlpha }),
    (n) => n.type === sdk.Button,
  )[0]
  const btnBeta = find(
    directive.data.render({ attrs: { file: SHARED_FILE }, sessionId: 'same-session-id', origin: originBeta }),
    (n) => n.type === sdk.Button,
  )[0]

  // Open on Alpha and edit draft.
  btnAlpha.props.onClick()
  markerButtons(h.renderCardPane())[0].props.onClick()
  draftCard(h.renderCardPane()).onDraftText('alpha private draft')
  assert.equal(draftCard(h.renderCardPane()).draftText, 'alpha private draft')
  const alphaDocKey1 = sdk.host.queryKeys.find((k) => k[0] === 'redline:doc')

  // Switch focus to Beta (same sessionId, same physical file, different profile namespace!).
  h.originAtoms.get(originAlpha).set({ status: 'unavailable', reason: 'surface-unfocused', revision: 'rbv:23' })
  h.originAtoms.get(originBeta).set(snapBeta1)
  await Promise.resolve()

  btnBeta.props.onClick()
  markerButtons(h.renderCardPane())[0].props.onClick()
  assert.equal(draftCard(h.renderCardPane()).draftText, '', 'Alpha draft must never bleed into Beta')
  draftCard(h.renderCardPane()).onDraftText('beta private draft')
  const betaDocKey = sdk.host.queryKeys.findLast((k) => k[0] === 'redline:doc')
  assert.notDeepEqual(betaDocKey, alphaDocKey1)

  // Switch back to Alpha (A -> B -> A with fresh revision rbv:25): Alpha draft intact under new revision queryKey.
  const archivedAttemptUrls = []
  const snapAlpha2 = makeVerifiedSnapshot({
    authorityIncarnation: 'inc:local:native:0',
    connectionId: 'local',
    profile: 'alpha',
    canonicalSessionId: 'same-session-id',
    revision: 'rbv:25',
    onRest: async (url) => {
      archivedAttemptUrls.push(url)
      const revoked = new Error('Review binding revision is no longer current')
      revoked.code = 'ERR_REVIEW_BINDING_REVOKED'
      throw revoked
    },
  })
  h.originAtoms.get(originBeta).set({ status: 'unavailable', reason: 'surface-unfocused', revision: 'rbv:24' })
  h.originAtoms.get(originAlpha).set(snapAlpha2)
  await Promise.resolve()

  assert.equal(draftCard(h.renderCardPane()).draftText, 'alpha private draft')
  const alphaDocKey2 = sdk.host.queryKeys.findLast((k) => k[0] === 'redline:doc')
  assert.notDeepEqual(alphaDocKey2, alphaDocKey1, 'A->B->A mints distinct queryKey per revision')

  // Revocation error on an OpenSpec change path must NOT trigger archiveFallbackPath retry!
  const openspecPath = 'O:\\workspaces\\openspec\\changes\\demo-change\\proposal.md'
  await assert.rejects(
    () =>
      h.plugin.internals.pollConditional(
        { rest: snapAlpha2.rest },
        new Map(),
        'doc:revoked',
        `/doc?path=${encodeURIComponent(openspecPath)}`,
      ),
    (err) => err && err.code === 'ERR_REVIEW_BINDING_REVOKED',
  )
  assert.equal(archivedAttemptUrls.length, 1, 'ERR_REVIEW_BINDING_REVOKED must never retry archiveFallbackPath')

  h.dispose()
})

test('Option B warming:true cold-discovery state machine: initial warming, refreshing retention, completed empty, superseded A->B->A discard, and unavailable', async () => {
  const recentCalls = []
  const snapR1 = makeVerifiedSnapshot({
    profile: 'alpha',
    canonicalSessionId: 'cold-chat',
    revision: 'rbv:101',
    onRest: async (url) => {
      recentCalls.push(url)
      return { items: [], warming: true }
    },
  })

  const h = await setupOptionB({ focusedInitial: snapR1 })

  // 1. Initial 200 { items: [], warming: true }:
  // Chip and standalone pane share ONE queryKey per revision, 5s interval, retry:false;
  // Pane shows loading (never definitive empty), Chip omits numeric 0 count.
  const warmingPayload = { items: [], warming: true }
  sdk.__setQueryResult('redline:recent', warmingPayload)

  const chipWarm = h.renderChip()
  const paneWarm = h.renderStandalonePane()
  const recentQueries = sdk.host.queries.filter((q) => q.queryKey[0] === 'redline:recent')
  assert.equal(recentQueries.length >= 2, true)
  assert.deepEqual(recentQueries[0].queryKey, recentQueries[1].queryKey, 'Chip and Pane share identical recent queryKey')
  assert.equal(recentQueries[0].refetchInterval, 5000)
  assert.equal(recentQueries[0].retry, false)

  // Chip must NEVER display numeric "0" during warming.
  if (chipWarm !== null) {
    const boldZero = find(chipWarm, (n) => n.type === 'b' && String(n.props?.children) === '0')
    assert.equal(boldZero.length, 0, 'Chip must never render 0 during warming:true')
  }
  const warmText = JSON.stringify(paneWarm)
  assert.equal(warmText.includes('No documents to review in this session.'), false, 'Warming must not render definitive empty copy')
  assert.equal(warmText.includes('loading'), true, 'Warming renders loading copy')

  // 2. Valid completed 200 { items: [...] } (!warming) populates documents; subsequent warming:true on SAME revision retains prior accepted list!
  const completedPayload = {
    items: [
      { path: SHARED_FILE, openCount: 1, sessionId: 'cold-chat' },
      { path: SECOND_FILE, openCount: 0, sessionId: 'cold-chat' },
    ],
  }
  sdk.__setQueryResult('redline:recent', completedPayload)
  const chipReady = h.renderChip()
  assert.ok(chipReady, 'Chip renders once completed items arrive')
  assert.equal(find(chipReady, (n) => n.type === 'b')[0]?.props.children, '2')

  const paneReady = h.renderStandalonePane()
  assert.ok(JSON.stringify(paneReady).includes('shared-plan.md'))

  // Repeated warming:true on same revision rbv:101 retains accepted 2-file list without clearing selection!
  sdk.__setQueryResult('redline:recent', { items: [], warming: true })
  const chipRefreshing = h.renderChip()
  assert.ok(chipRefreshing, 'Same-revision warming retains accepted count')
  assert.equal(find(chipRefreshing, (n) => n.type === 'b')[0]?.props.children, '2')
  const paneRefreshing = h.renderStandalonePane()
  assert.ok(JSON.stringify(paneRefreshing).includes('shared-plan.md'), 'Same-revision warming retains active selection')

  // 3. Valid completed empty 200 { items: [] } (!warming) hides Chip and shows standalone empty state without clearing drafts.
  sdk.__setQueryResult('redline:recent', { items: [] })
  assert.equal(h.renderChip(), null, 'Completed empty array hides Chip')
  const paneEmpty = h.renderStandalonePane()
  assert.ok(JSON.stringify(paneEmpty).includes('No documents to review in this session.'))

  // 4. Superseded completion after A->B->A revision change is rejected/discarded before touching new revision state.
  let resolveSlowR1
  const slowSnapR1 = makeVerifiedSnapshot({
    profile: 'alpha',
    canonicalSessionId: 'cold-chat',
    revision: 'rbv:201',
    onRest: () =>
      new Promise((resolve) => {
        resolveSlowR1 = resolve
      }),
  })
  h.$focused.set(slowSnapR1)
  h.renderStandalonePane()
  const slowQueryFn = sdk.host.queries.findLast((q) => q.queryKey[0] === 'redline:recent').queryFn
  const inFlightOld = slowQueryFn()

  // Focus flips to B then back to A under rbv:203 before slowQueryFn settles.
  const snapR3 = makeVerifiedSnapshot({
    profile: 'alpha',
    canonicalSessionId: 'cold-chat',
    revision: 'rbv:203',
  })
  h.$focused.set(snapR3)
  resolveSlowR1({ items: [{ path: SHARED_FILE, openCount: 1, sessionId: 'cold-chat' }] })
  await assert.rejects(() => inFlightOld, /no longer|revoked|superseded/i)

  // 5. Malformed payload or ambiguous focus renders unavailable state (never definitive empty) and suppresses Chip.
  sdk.__setQueryResult('redline:recent', { malformed: 'not-items-array' })
  assert.equal(h.renderChip(), null)
  const paneMalformed = JSON.stringify(h.renderStandalonePane())
  assert.equal(paneMalformed.includes('No documents to review in this session.'), false)
  assert.equal(/unavailable/i.test(paneMalformed), true)

  h.$focused.set({ status: 'ambiguous', reason: 'conflicting-lineage-roots', revision: 'rbv:204' })
  assert.equal(h.renderChip(), null)
  const paneAmbiguous = JSON.stringify(h.renderStandalonePane())
  assert.equal(paneAmbiguous.includes('No documents to review in this session.'), false)
  assert.equal(/unavailable|ambiguous/i.test(paneAmbiguous), true)

  h.dispose()
})
