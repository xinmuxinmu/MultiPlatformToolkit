/* Numerical star-miner runner. No browser, native client, network or credentials.
 * Only pinned pure state/layout/collision functions from the official bundle
 * are evaluated. Real play uses elapsed wall time and emits actual catches.
 */
"use strict";
const fs = require("node:fs");
const vm = require("node:vm");
const crypto = require("node:crypto");
const readline = require("node:readline");
const {performance} = require("node:perf_hooks");
const DIGEST = "240f07af3447348f435301cee8d983959a44f43b68bd131fe8311fac55f2f8c9";

function section(source, start, end) {
  const a = source.indexOf(start), b = source.indexOf(end, a + start.length);
  if (a < 0 || b < a) throw Error("official section missing");
  return source.slice(a, b);
}

function loadRules(file, now = Date.now) {
  const bytes = fs.readFileSync(file);
  if (crypto.createHash("sha256").update(bytes).digest("hex") !== DIGEST) throw Error("official hash");
  const source = bytes.toString("utf8");
  class ClockDate extends Date { static now() { return now(); } }
  const context = vm.createContext({
    i1: spec => spec, s9: {}, dJ: Array.from, dK: array => array,
    cT: true, d0: value => value === true || Number(value) === 1, c0: () => "", Date: ClockDate,
  }, {codeGeneration:{strings:false, wasm:false}});
  const reducers = section(source, 'aA={VIDEO_ANDROID:', ',aY=az.actions,aK=az.reducer');
  const layout = section(source, 'd4={x:393,y:148}', ',fu=_().memo');
  const collision = section(source, 'fl=function', ',fp=_().memo');
  const moving = section(source, 'eO=(0,k.useMemo)(function(){for(var e=d7(', '},[eE,f,g,eb]),eT=');
  vm.runInContext('var '+reducers+';var '+layout+';var '+collision+';'+
    'var movingLayout='+moving.slice('eO=(0,k.useMemo)('.length)+'};', context, {timeout:2000});
  return context;
}

class MinerLevel {
  constructor(rules, level, resetKey, clock = {now:Date.now, mono:() => performance.now()}) {
    this.rules = rules; this.clock = clock; this.level = level; this.caught = new Set();
    this.state = JSON.parse(JSON.stringify(rules.aE));
    this.reduce('bootHydrated', {energyCurrent:1});
    this.reduce('startGame', level);
    // A fresh local state is used for each server level. The real cumulative
    // score and reset key are supplied by the authenticated Python controller.
    this.reduce('beginPreparedStage');
    this.state.stageResetKey = resetKey;
    this.began = clock.mono(); this.last = this.began;
    this.angle = 0; this.direction = 1; this.shot = null;
    this.shots = 0; this.misses = 0;
    const staticProps = [];
    level.PropList.forEach((prop, index) => {
      const type = rules.ft(prop.PropType);
      if (!type || type === 'angel' || type === 'ghost') return;
      const size = rules.fs(type);
      staticProps.push({key:type+'-'+index,group:type,file:'',prop,...size});
    });
    const groups = rules.fe(staticProps, 600);
    this.static = ['correctAlbum','wrongAlbum','stone','heart'].flatMap(key => groups[key]);
    rules.eE = level.PropList; rules.f = level.LevelNo; rules.g = resetKey; rules.eb = 600;
    this.moving = rules.movingLayout();
    this.total = this.static.length + this.moving.length;
    if (this.total !== level.PropList.length) throw Error('unrepresented props');
  }
  reduce(name, payload) { this.rules.az.reducers[name](this.state, {payload}); }
  movingBox(prop, elapsed) {
    return [prop.startX+prop.travel*this.rules.fd(prop,elapsed),
      prop.y+this.rules.fl(prop,elapsed), prop.width, prop.height];
  }
  target(angle, elapsed) {
    const objects = this.static.concat(this.moving.map(prop => ({...prop,box:this.movingBox(prop,elapsed+620)})));
    let nearest = null;
    for (const prop of objects) {
      if (this.caught.has(prop.key)) continue;
      const distance = this.rules.ff(angle, prop.box);
      if (distance !== null && (!nearest || distance < nearest.distance)) nearest = {...prop,distance};
    }
    return nearest;
  }
  hitLength(prop, angle) {
    const rad = angle*Math.PI/180, box = prop.box;
    return Math.max(60,Math.min(1100,
      (box[0]+box[2]/2-393)*(-Math.sin(rad))+(266+box[1]+box[3]/2-148)*Math.cos(rad)-34));
  }
  launch(target, now) {
    const length = this.hitLength(target,this.angle);
    const duration = this.rules.d5(length,target.prop.HookRecoverSpeed);
    this.shot = {target,length,duration,launched:now,angle:this.angle,extraFrame:false};
    this.shots++; this.reduce('launchHook');
  }
  tick() {
    if (this.state.gamePhase !== 'playing') return;
    const now = this.clock.mono(), elapsed = now-this.began, delta = Math.min(32,now-this.last);
    this.last = now;
    // Match the official one-second countdown. A catch finishing after the
    // deadline is never appended to the action timeline.
    if (elapsed >= this.level.DurationSeconds*1000) { this.reduce('setTimer',0); return; }
    if (this.shot) {
      const shot = this.shot;
      if (shot.bound === undefined) {
        if (now-shot.launched < 620) return;
        if (!shot.extraFrame) { shot.extraFrame = true; return; }
        shot.bound = now;
        let hit = true;
        const moving = this.moving.find(prop => prop.key === shot.target.key);
        if (moving) {
          const distance = this.rules.ff(shot.angle,this.movingBox(moving,elapsed));
          hit = distance !== null && distance <= shot.length+34+18;
        }
        shot.hit = hit;
        this.reduce('bindCatchTarget', hit ? shot.target.type : null);
        if (!hit) shot.duration = this.rules.d5(shot.length,600);
      } else if (now-shot.bound >= shot.duration) {
        if (shot.hit) {
          this.caught.add(shot.target.key);
          this.reduce('resolveCatch',{type:shot.target.type,prop:shot.target.prop});
        } else { this.misses++; this.reduce('completeHookMiss'); }
        this.shot = null;
        if (this.total > 0 && this.caught.size >= this.total) this.reduce('finishCurrentStage');
      }
      return;
    }
    this.angle += .04*this.direction*delta;
    if (this.angle >= 52) { this.angle = 52; this.direction = -1; }
    else if (this.angle <= -52) { this.angle = -52; this.direction = 1; }
    const target = this.target(this.angle,elapsed);
    // Use the first currently intersected non-negative object. If only
    // negative objects remain, catching them is required for an early finish.
    if (target) {
      const positiveLeft = this.level.PropList.some((prop,index) => {
        const type = this.rules.ft(prop.PropType);
        const key = type === 'angel' || type === 'ghost' ? type+'-'+this.level.LevelNo+'-'+index : type+'-'+index;
        return Number(prop.Score) >= 0 && !this.caught.has(key);
      });
      if (Number(target.prop.Score) >= 0 || !positiveLeft) this.launch(target,now);
    }
  }
  result() {
    if (this.state.gamePhase !== 'level_settling') throw Error('unfinished level');
    const {OrderID,...settlement} = this.state.settleLevelRequest;
    return {settlement,score:this.state.score,shots:this.shots,misses:this.misses,
      caught:this.caught.size,all_caught:this.total > 0 && this.caught.size === this.total,
      elapsed_ms:Math.round(this.clock.mono()-this.began)};
  }
}

function probe(file) {
  let tick = 1900000000000;
  const rules = loadRules(file,() => tick);
  const level = {LevelNo:1,TargetScore:1,DurationSeconds:20,CurrentScore:0,
    PropList:[{PropType:1,Score:100,HookRecoverSpeed:600,Extra:{CorrectCover:{AlbumID:123}}}]};
  const game = new MinerLevel(rules,level,1,{now:() => tick,mono:() => tick});
  for (let i=0;i<2000 && game.state.gamePhase === 'playing';i++) {tick += 16;game.tick();}
  const result = game.result();
  if (!result.all_caught || result.score !== 100 || result.settlement.ActionTimeline.length !== 1 ||
      result.settlement.ActionTimeline[0].Extra.CatchPropAction.Extra.CorrectCover.AlbumID !== 123 ||
      result.elapsed_ms < 780) throw Error('catch probe');
  // Match the numeric composition observed in the December production start.
  // Rendering metadata is deliberately absent. No image or audio is fetched.
  const profile = [[1,100,540],[1,100,540],[1,100,540],[2,0,470],[2,0,470],
    [5,50,135],[5,50,135],[5,50,135],[3,200,620],[4,500,600],[6,-500,600]];
  const full = new MinerLevel(rules,{LevelNo:2,TargetScore:300,DurationSeconds:23,CurrentScore:100,
    PropList:profile.map(([PropType,Score,HookRecoverSpeed]) => ({PropType,Score,HookRecoverSpeed}))},2,
    {now:() => tick,mono:() => tick});
  for (let i=0;i<2000 && full.state.gamePhase === 'playing';i++) {tick += 16;full.tick();}
  const fullResult = full.result();
  const counts = new Map(), scores = new Map();
  for (const prop of full.level.PropList) {
    counts.set(prop.PropType,(counts.get(prop.PropType)||0)+1); scores.set(prop.PropType,prop.Score);
  }
  let computed = 100, previous = fullResult.settlement.LevelStartAt;
  for (const action of fullResult.settlement.ActionTimeline) {
    const kind = action.Extra.CatchPropAction.PropType;
    if (!(counts.get(kind)>0) || action.ActionAt-previous<780) throw Error('full trace probe');
    counts.set(kind,counts.get(kind)-1); computed += scores.get(kind); previous = action.ActionAt;
  }
  if (computed !== fullResult.score || fullResult.caught < 1) throw Error('full score probe');
  return {ok:true,score:result.score,catches:1,collision:rules.ff(0,[350,100,80,130]) !== null};
}

async function main() {
  const [file,mode] = process.argv.slice(2);
  if (mode === '--probe') { process.stdout.write(JSON.stringify(probe(file))+'\n'); return; }
  if (mode !== '--play') throw Error('mode');
  const rules = loadRules(file);
  const lines = readline.createInterface({input:process.stdin,crlfDelay:Infinity});
  process.stdout.write(JSON.stringify({ready:true})+'\n');
  for await (const line of lines) {
    if (line.length > 100000) throw Error('input length');
    const request = JSON.parse(line);
    const game = new MinerLevel(rules,request.level,request.reset_key);
    while (game.state.gamePhase === 'playing') {
      await new Promise(resolve => setTimeout(resolve,16));
      game.tick();
    }
    process.stdout.write(JSON.stringify(game.result())+'\n');
  }
}

if (require.main === module) main().catch(() => {process.stdout.write(JSON.stringify({error:'numerical runner failed'})+'\n');process.exitCode=1;});
module.exports = {loadRules,MinerLevel,probe};
