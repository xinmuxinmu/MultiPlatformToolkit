/* Numeric game runner for the production QQ Music merge arena.
 * Assets are official, pinned by SHA256 in merge_game.py. This file does not
 * load a browser, a native music client, network code, cookies or account IDs.
 */
"use strict";
const fs = require("node:fs");
const vm = require("node:vm");
const crypto = require("node:crypto");
const {performance} = require("node:perf_hooks");
const readline = require("node:readline");

function loadAssets(enginePath, gamePath) {
  const definitions = [
    [enginePath, "1195fbb17f8a7376cf154a872e8112b77d1aaea78dce8cbbebc18b87e35c955d", "})({1:", 3],
    [gamePath, "ad47ea45dd25723f6d35c91617d95cf2a4a10d79b806847e145a494bda1443d3", "}({MergeArenaAudio:", 2],
  ];
  const tables = definitions.map(([file, digest, marker, offset]) => {
    const raw = fs.readFileSync(file);
    if (crypto.createHash("sha256").update(raw).digest("hex") !== digest) throw Error("asset hash");
    const source = raw.toString("utf8");
    const start = source.indexOf(marker);
    if (start < 0) throw Error("asset wrapper");
    const context = vm.createContext({
      cc:{_RF:{push(){},pop(){}},sys:{}},
      console:{log(){},warn(){}}, setTimeout, clearTimeout,
    });
    // Capture the Browserify table without invoking its browser entry points.
    vm.runInContext("(function(modules){globalThis.modules=modules})(" + source.slice(start + offset), context, {timeout:5000});
    const cache = {};
    function load(key) {
      if (cache[key]) return cache[key].exports;
      const entry = context.modules[key];
      if (!entry) throw Error("missing official module");
      const module = cache[key] = {exports:{}};
      entry[0](name => load(entry[1][name] || name), module, module.exports);
      return module.exports;
    }
    return load;
  });
  const b = tables[0](368), runtime = tables[1]("merge_arena_runtime"), tuning = tables[1]("merge_arena_tuning");
  if (String(b.b2_version) !== "2.3.2" || runtime.BOARD.width !== 570 || tuning.PHYSICS.gravity !== 1200) throw Error("unexpected official rules");
  return {b, runtime, tuning};
}

function normalizeResponse(raw) {
  return {createdAt:raw.CreatedAt,levelInfos:raw.LevelInfos.map(level => {
    const zeroBased = level.MergeItemRules.some(item => item.Level === 0);
    return {levelNo:level.LevelNo,targetScore:level.TargetScore,durationSeconds:level.DurationSeconds,
      mergeItemRules:level.MergeItemRules.map(item => ({level:item.Level+(zeroBased?1:0),dropPercent:item.DropPercent,mergeScore:item.MergeScore})),
      award:{awardNum:level.Award.AwardNum,awardName:level.Award.AwardName}};
  }),gameConf:{
    reviveConf:{maxTimes:raw.GameConf.ReviveConf.MaxTimes,addSeconds:raw.GameConf.ReviveConf.AddSeconds,clearTopPercent:raw.GameConf.ReviveConf.ClearTopPercent},
    objectInfo:{name:raw.GameConf.ObjectInfo.Name,supportColor:raw.GameConf.ObjectInfo.SupportColor},
    rewardMultiplier:raw.GameConf.RewardMultiplier}};
}

class BoardPhysics {
  constructor(assets, session) {
    this.assets=assets; this.session=session; this.bodies=new Map();
    this.pendingAdd=[]; this.pendingRemove=[]; this.merges=0; this.drops=0;
    this.newWorld();
  }
  newWorld() {
    const {b,runtime,tuning}=this.assets, board=runtime.BOARD, p=tuning.PHYSICS;
    this.world=new b.b2World(new b.b2Vec2(0,-p.gravity/32));
    this.world.SetAllowSleeping(true); this.bodies.clear(); this.pendingAdd=[]; this.pendingRemove=[];
    const height=board.spawnY-board.floorY+600;
    for(const [x,y,w,h] of [[-(board.width/2+50),(board.floorY+board.spawnY)/2,100,height],
      [board.width/2+50,(board.floorY+board.spawnY)/2,100,height],[0,board.floorY-50,board.width+400,100]]) {
      const def=new b.b2BodyDef(); def.position.Set(x/32,y/32);
      const body=this.world.CreateBody(def), shape=new b.b2PolygonShape();
      shape.SetAsBox(w/64,h/64);
      const fixture=new b.b2FixtureDef(); fixture.shape=shape; fixture.friction=p.wallFriction; fixture.restitution=p.wallRestitution;
      body.CreateFixture(fixture);
    }
    const listener=new b.b2ContactListener();
    listener.BeginContact=contact => {
      const first=contact.GetFixtureA().GetBody().GetUserData(), second=contact.GetFixtureB().GetBody().GetUserData();
      if(!first || !second) return;
      // Exactly the production view's callback. The official board removes
      // consumed IDs immediately, preventing duplicate contact awards. Bodies
      // are added after Step and released after update, when Box2D is unlocked.
      const velocity=(first.vx+second.vx)*p.mergeDrift;
      const merged=this.session.board.mergeBadges(first.id,second.id,velocity,p.mergeKick);
      if(!merged) return;
      this.merges++; this.pendingRemove.push(first.id,second.id);
      if(merged.level<runtime.MAX_MEDAL_LEVEL) this.pendingAdd.push(merged);
    };
    this.world.SetContactListener(listener);
  }
  spawn(piece) {
    const {b,tuning}=this.assets,p=tuning.PHYSICS,def=new b.b2BodyDef();
    def.type=b.b2BodyType.b2_dynamicBody; def.position.Set(piece.x/32,piece.y/32);
    def.linearVelocity.Set(piece.vx/32,piece.vy/32); def.fixedRotation=p.fixedRotation; def.bullet=p.bullet;
    def.allowSleep=true; def.awake=true;
    const body=this.world.CreateBody(def),fixture=new b.b2FixtureDef();
    fixture.shape=new b.b2CircleShape(piece.radius/32); fixture.density=p.badgeDensity;
    fixture.friction=p.badgeFriction; fixture.restitution=p.badgeRestitution;
    body.SetUserData(piece); body.CreateFixture(fixture); this.bodies.set(piece.id,body);
  }
  sync(dt) {
    const {runtime}=this.assets;
    for(const piece of this.session.board.pieces) {
      const body=this.bodies.get(piece.id); if(!body) throw Error("missing physical body");
      const position=body.GetPosition(),velocity=body.GetLinearVelocity();
      piece.x=position.x*32; piece.y=position.y*32; piece.vx=velocity.x*32; piece.vy=velocity.y*32;
      piece.age+=dt; if(piece.y+piece.radius<runtime.BOARD.deathLineY) piece.entered=true;
    }
    this.session.board.tick(dt);
  }
  step() {
    this.world.Step(1/60,10,10);
    // Cocos flushes delayed body/shape initialization after Step.
    for(const piece of this.pendingAdd) this.spawn(piece);
    this.pendingAdd=[];
    for(const id of this.pendingRemove) {
      const body=this.bodies.get(id); if(body){this.world.DestroyBody(body);this.bodies.delete(id);}
    }
    this.pendingRemove=[];
  }
  chooseX(level) {
    const board=this.session.board,r=board.radius(level),half=this.assets.runtime.BOARD.width/2;
    const clamp=x=>Math.max(-half+r,Math.min(half-r,x));
    const candidates=[];
    for(let x=-half+r;x<=half-r;x+=18) candidates.push(x);
    candidates.push(half-r,0);
    for(const piece of board.pieces) candidates.push(clamp(piece.x));
    let best=0,bestCost=Infinity;
    for(const x of candidates) {
      let surface=this.assets.runtime.BOARD.floorY+r,hit=null;
      for(const piece of board.pieces) {
        const dx=Math.abs(piece.x-x),sum=r+piece.radius;
        if(dx>=sum) continue;
        const y=piece.y+Math.sqrt(sum*sum-dx*dx);
        if(y>surface){surface=y;hit=piece;}
      }
      const match=hit && hit.level===level && level<8;
      // Legal pointer placement based solely on the currently visible board.
      const cost=surface-(match?700:0)+(match?Math.abs(hit.x-x)*2:Math.abs(x)*0.02);
      if(cost<bestCost){best=x;bestCost=cost;}
    }
    return clamp(best);
  }
  drop() {
    const level=this.session.drop(); if(level===null) return false;
    const piece=this.session.board.addPiece(level,this.chooseX(level),this.assets.runtime.BOARD.spawnY,0,-this.assets.tuning.PHYSICS.dropSpeed);
    this.spawn(piece); this.drops++; return true;
  }
}

async function createGame(assets, raw, options={}) {
  const response=normalizeResponse(raw);
  const adapter={generateOrderId:async()=>"local-game",startGame:async()=>response,track(){}};
  const session=new assets.runtime.MergeArenaSession(adapter, options.now || (()=>Date.now()), options.random || Math.random);
  await session.begin();
  return {session,physics:new BoardPhysics(assets,session)};
}

function frame(game,dt) {
  const {session,physics}=game;
  const wasRunning=session.phase==="running"&&!session.paused;
  if(!wasRunning) return null;
  if(session.canDrop) physics.drop();
  physics.sync(Math.min(dt,0.25));
  const outcome=session.update(dt);
  physics.step();
  session.board.events=[];
  return outcome;
}

function outcome(game,elapsed) {
  const session=game.session;
  if(session.phase==="failed") session.record(session.failureReason);
  return {results:session.results,drops:game.physics.drops,merges:game.physics.merges,
    elapsed_ms:Math.floor(elapsed),passed_count:session.passedCount};
}

async function play(assets,raw) {
  const game=await createGame(assets,raw),started=performance.now();
  let previous=started,transitionAt=null,nextFrameAt=started+1000/60;
  const deadline=raw.LevelInfos.reduce((sum,level)=>sum+level.DurationSeconds,0)*1000+30000;
  return new Promise((resolve,reject)=>{
    function tick() {
      try {
        const current=performance.now(),dt=(current-previous)/1000; previous=current;
        if(current-started>deadline) throw Error("runtime deadline");
        if(game.session.phase==="transition") {
          if(game.session.levelIndex+1>=game.session.response.levelInfos.length) return resolve(outcome(game,current-started));
          if(transitionAt===null) transitionAt=current;
          if(current-transitionAt>=assets.tuning.PACING.levelPassDelaySeconds*1000) {
            game.session.enterNextLevel(); game.physics.newWorld(); transitionAt=null;
          }
        } else {
          frame(game,dt);
          if(game.session.phase==="failed") return resolve(outcome(game,current-started));
        }
        // No catch-up steps: each physical frame is driven by elapsed real time.
        nextFrameAt+=1000/60;
        if(nextFrameAt<performance.now()) nextFrameAt=performance.now()+1000/60;
        setTimeout(tick,Math.max(0,nextFrameAt-performance.now()));
      } catch(error) {reject(error);}
    }
    setTimeout(tick,1000/60);
  });
}

async function selfTest(assets) {
  let now=1700000000000;
  const raw={CreatedAt:now,GameConf:{ReviveConf:{MaxTimes:1,AddSeconds:30,ClearTopPercent:25},
    ObjectInfo:{Name:"offline fixture",SupportColor:"#ffffff"},RewardMultiplier:2},LevelInfos:[{LevelNo:1,TargetScore:8,DurationSeconds:60,
    MergeItemRules:[{Level:1,DropPercent:100,MergeScore:1},{Level:2,DropPercent:0,MergeScore:2},{Level:3,DropPercent:0,MergeScore:3}],
    Award:{AwardNum:1,AwardName:"offline fixture"}}]};
  const game=await createGame(assets,raw,{now:()=>now,random:()=>0.1});
  let steps=0;
  for(;steps<3600 && game.session.phase==="running";steps++){now+=1000/60;frame(game,1/60);}
  const result=outcome(game,steps*1000/60);
  if(result.passed_count!==1 || result.merges<1 || result.results[0].score<8) throw Error("physical merge smoke failed");
  // Distinct levels must only collide; contact cannot award a merge.
  const separate=await createGame(assets,raw,{now:()=>now,random:()=>0.1});
  const board=separate.session.board;
  separate.physics.spawn(board.addPiece(1,0,-397));
  separate.physics.spawn(board.addPiece(2,0,-280));
  for(let index=0;index<180;index++){separate.physics.sync(1/60);separate.physics.step();}
  if(board.score!==0 || board.pieces.length!==2) throw Error("unequal contact merged");
  const top=await createGame(assets,raw,{now:()=>now,random:()=>0.1});
  top.physics.spawn(top.session.board.addPiece(7,0,-284.5));
  top.physics.spawn(top.session.board.addPiece(7,0,50));
  for(let index=0;index<180;index++){top.physics.sync(1/60);top.physics.step();}
  if(top.session.board.pieces.length!==0 || top.physics.bodies.size!==0 || top.physics.merges!==1) throw Error("top medal retained");
  // Direct state fixtures verify the unmodified official timer/ruling methods;
  // these fixtures never enter play() or an account settlement.
  const weighted=JSON.parse(JSON.stringify(raw));
  weighted.LevelInfos[0].MergeItemRules[0].DropPercent=25;
  weighted.LevelInfos[0].MergeItemRules[1].DropPercent=75;
  let randomIndex=0;
  const randomValues=[0,0.249999,0.25,0.999999];
  const picked=await createGame(assets,weighted,{now:()=>now,random:()=>randomValues[randomIndex++%4]});
  if(picked.session.nextLevel!==1 || picked.session.upcomingLevel!==1 || picked.session.pick()!==2 || picked.session.pick()!==2) throw Error("weighted queue differs");
  const timeoutRaw=JSON.parse(JSON.stringify(raw));timeoutRaw.LevelInfos[0].DurationSeconds=1;
  const timed=await createGame(assets,timeoutRaw,{now:()=>now,random:()=>0.1});
  timed.session.drop();timed.session.pause("offline");
  timed.session.update(0.25);if(timed.session.remainingSeconds!==1) throw Error("paused timer moved");
  timed.session.resume("offline");
  for(let index=0;index<4;index++){now+=250;timed.session.update(0.25);}
  if(timed.session.failureReason!==2 || timed.session.phase!=="failed") throw Error("timeout differs");
  const over=await createGame(assets,raw,{now:()=>now,random:()=>0.1});
  over.session.drop();
  const obstructing=over.session.board.addPiece(1,0,154);obstructing.entered=true;
  for(let index=0;index<4;index++){over.session.board.tick(0.25);over.session.update(0.25);}
  if(over.session.failureReason!==3) throw Error("overline differs");
  return {ok:true,box_version:"2.3.2",physical_merges:result.merges,score:result.results[0].score,top_medal_removed:true,
    drops:result.drops,simulated_ms:result.elapsed_ms,unequal_contact_score:board.score,
    weighted_queue:true,paused_timer:true,timeout_reason:timed.session.failureReason,overline_reason:over.session.failureReason};
}

async function main() {
  const assets=loadAssets(process.argv[2],process.argv[3]);
  if(process.argv[4]==="--probe") {console.log(JSON.stringify(await selfTest(assets)));return;}
  if(process.argv[4]!=="--play") throw Error("runner mode");
  console.log(JSON.stringify({ready:true}));
  const input=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
  const line=await new Promise(resolve=>input.once("line",resolve)); input.close();
  const result=await play(assets,JSON.parse(line));
  console.log(JSON.stringify(result));
}
if(require.main===module) main().catch(()=>{console.log(JSON.stringify({error:"合成勋章规则运行未确认"}));process.exitCode=1;});
module.exports={loadAssets,normalizeResponse,BoardPhysics,createGame,frame,outcome,selfTest};
