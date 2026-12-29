'use strict'
// Pure numerical execution. No browser, native input, network or credentials.
const fs = require('node:fs')
const crypto = require('node:crypto')
const vm = require('node:vm')
const { performance } = require('node:perf_hooks')

const DIGEST = 'ab6b66b3623e263877ba91cdb65705249a1330a5fa778150e1d3a150b61544cf'
function loadRules(filename) {
  const raw = fs.readFileSync(filename)
  if (raw.length > 250000 || crypto.createHash('sha256').update(raw).digest('hex') !== DIGEST) {
    throw new Error('unverified_rules')
  }
  const source = raw.toString('utf8')
  const start = source.indexOf('function(){function t(t){Object.assign(this,{canvas:"",imgEnvUrl:"",size:200')
  const end = source.indexOf(';window.requestAnimFrame=', start)
  if (start < 0 || end <= start || end - start > 10000) throw new Error('unverified_physics')
  // Only packet motion, rectangle collision and score callbacks are evaluated.
  const physics = source.slice(start, end)
  const context = vm.createContext({
    window: { innerWidth: 390 }, Image: class {},
    requestAnimationFrame() { throw new Error('external_frame_loop_forbidden') }
  }, { codeGeneration: { strings: false, wasm: false } })
  const Rules = vm.runInContext('var Rules=(' + physics + ';Rules', context, { timeout: 500 })
  return { Rules, digest: DIGEST }
}

async function play(filename) {
  const { Rules, digest } = loadRules(filename)
  let score = 0
  let combo = 0
  let taps = 0
  let frames = 0
  const width = 390
  const height = 844
  const canvas = { offsetWidth: width, offsetHeight: height, style: {},
    getContext() { return { clearRect() {}, drawImage() {} } },
    getBoundingClientRect() { return { left: 0, top: 0 } }, addEventListener() {} }
  const game = new Rules({ canvas, density: 6, envMax: 7, speed: 22,
    callbackHit(actualScore, actualCombo) { score = actualScore; combo = actualCombo },
    callbackMiss() { combo = 0 } })
  const trace = crypto.createHash('sha256')
  const began = performance.now()
  let lastTap = -150
  while (performance.now() - began < 6000) {
    game.update()
    frames++
    const elapsed = performance.now() - began
    if (elapsed - lastTap >= 150) {
      const visible = game.envList.map(packet => ({
        x: (packet.x + packet.scale * game.imgEnv.imgWidth / 2) / 2,
        y: (packet.y + packet.scale * game.imgEnv.imgHeight / 2) / 2
      })).filter(packet => packet.x > 0 && packet.x < width && packet.y > 0 && packet.y < height)
      visible.sort((a, b) => b.y - a.y)
      if (visible.length) {
        const point = visible[0]
        game.handleTouchStart({ clientX: point.x, clientY: point.y })
        trace.update(JSON.stringify([frames, point.x, point.y, score, combo]))
        taps++
        lastTap = elapsed
      }
    }
    await new Promise(resolve => setTimeout(resolve, 1000 / 60))
  }
  game.pause()
  const elapsed = performance.now() - began
  if (elapsed < 6000 || frames < 100 || taps < 1 || score < 1 || game.score !== score) {
    throw new Error('gameplay_unverified')
  }
  // The official first-round UI closes over initial Et=0. Its four-hit bonus
  // branch therefore records no HitStreakNum. Do not invent extra streak awards.
  return { rules_sha256: digest, duration_ms: Math.floor(elapsed), frames, taps,
    hit_num: score, hit_streak_num: 0, trace_sha256: trace.digest('hex'),
    method: 'official_numerical_rules', viewport: [width, height] }
}

async function main() {
  if (process.argv.length !== 4 || !['check', 'play'].includes(process.argv[2])) throw new Error('invalid_mode')
  const result = process.argv[2] === 'check'
    ? { verified: true, rules_sha256: loadRules(process.argv[3]).digest }
    : await play(process.argv[3])
  process.stdout.write(JSON.stringify(result) + '\n')
}
main().catch(() => { process.stderr.write('rain_rules_unverified\n'); process.exitCode = 1 })
