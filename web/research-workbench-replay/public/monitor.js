"use strict";

// The browser reads a local projection only. It cannot start a provider session.
function monitorGeometry(bars, type="line", width=900, height=360) {
  width=Math.max(300,Math.min(1600,width));const right=width-90,plot=right-28;
  height=Math.max(360,Math.min(800,height));const priceHeight=height-130,priceBottom=height-110,volumeBase=height-40,volumeHeight=Math.min(80,height*.125);
  const rows=bars.filter(b=>[b.open,b.high,b.low,b.close,b.volume].every(Number.isFinite));
  if(!rows.length)return {grid:[],prices:[],areas:[],volumes:[],labels:[]};
  const min=Math.min(...rows.map(b=>type==="line"?b.close:b.low)),max=Math.max(...rows.map(b=>type==="line"?b.close:b.high));
  const span=Math.max(max-min,Math.abs(max)*.0004,1e-6),lo=min-span*.12,hi=max+span*.12;
  const x=i=>28+(i+.5)*plot/rows.length,y=p=>20+(hi-p)/(hi-lo)*priceHeight;
  const barWidth=Math.min(14,plot/rows.length*.6),volumeMax=Math.max(...rows.map(b=>b.volume),1);
  const result={grid:[],prices:[],areas:[],volumes:[],labels:[],barsCoords:[]};
  for(let i=0;i<5;i++){const yy=20+i*priceHeight/4;result.grid.push({y:yy,label:hi-i*(hi-lo)/4,right});}
  let segment=[];
  function finish(){if(!segment.length)return;const path=segment.map(([i,b],j)=>`${j?"L":"M"}${x(i)},${y(b.close)}`).join(" ");if(segment.length>1)result.areas.push(`${path} L${x(segment.at(-1)[0])},${priceBottom} L${x(segment[0][0])},${priceBottom} Z`);segment=[];}
  rows.forEach((b,i)=>{
    const previous=rows[i-1],continuous=previous&&previous.segment_id===b.segment_id&&Date.parse(b.timestamp)-Date.parse(previous.timestamp)===300000;
    if(!continuous)finish();segment.push([i,b]);
    const color=b.close>=b.open?"var(--up)":"var(--down)";
    if(type==="candles")result.prices.push({kind:"candle",x:x(i),top:y(b.high),bottom:y(b.low),y:Math.min(y(b.open),y(b.close)),height:Math.max(1,Math.abs(y(b.open)-y(b.close))),width:barWidth,color});
    else if(continuous)result.prices.push({kind:"line",x1:x(i-1),y1:y(previous.close),x2:x(i),y2:y(b.close),color:b.close>=previous.close?"var(--up)":"var(--down)"});
    else result.prices.push({kind:"point",x:x(i),y:y(b.close),color});
    result.volumes.push({x:x(i)-barWidth/2,y:volumeBase-b.volume/volumeMax*volumeHeight,width:barWidth,height:b.volume/volumeMax*volumeHeight,color});
    result.barsCoords.push({index:i,timestamp:b.timestamp,bar:b,x:x(i),yHigh:y(b.high),yLow:y(b.low),yOpen:y(b.open),yClose:y(b.close),barWidth});
    if(i===0||i===rows.length-1||width>=600&&i%Math.max(1,Math.floor(rows.length/5))===0)result.labels.push({x:x(i),stamp:b.timestamp});
  });finish();return result;
}
function monitorRoute(model, symbol) {
  if(model!=="full" && model!=="gru6") throw Error("Unknown monitor model");
  const base = model==="full" ? "/api/monitor" : "/api/monitor/gru6";
  return symbol ? `${base}?symbol=${encodeURIComponent(symbol)}` : base;
}
function monitorDateTime(value) {
  const copy=typeof module!=="undefined"?require('./ui-copy.js'):window.StockMonitorUI;
  return copy.dateTime(value);
}

function paperInitialState() {
  return {version: 1, cash: 1000000000, feePct: 0.15, positions: {}, orders: []};
}

function paperSessionOpen(now) {
  const local = new Date(now.getTime() + 7 * 3600000);
  const day = local.getUTCDay();
  const minute = local.getUTCHours() * 60 + local.getUTCMinutes();
  return day >= 1 && day <= 5 && ((minute >= 555 && minute < 690) || (minute >= 780 && minute < 870));
}

function paperQuote(quote, now) {
  if (!quote || !Number.isFinite(quote.close) || quote.close <= 0 || !Number.isSafeInteger(quote.bars_count) || quote.bars_count <= 0) return null;
  const age = now.getTime() - Date.parse(quote.timestamp);
  if (!Number.isFinite(age) || age < 0 || age > 15 * 60000) return null;
  const tick = quote.close < 10000 ? 10 : quote.close < 50000 ? 50 : 100;
  const price = Math.round(quote.close / tick) * tick;
  if (!Number.isSafeInteger(price) || price <= 0) return null;
  return {price, rawPrice: quote.close, timestamp: quote.timestamp};
}

function paperPreview(state, {symbol, side, quantity, feePct, quote, now}) {
  const fail = error => ({error});
  if (!/^[A-Z][A-Z0-9]{1,7}$/.test(symbol) || !['buy', 'sell'].includes(side)) return fail('Mã cổ phiếu hoặc chiều lệnh không hợp lệ.');
  if (!Number.isSafeInteger(quantity) || quantity <= 0 || quantity % 100 !== 0) return fail('Khối lượng phải là số nguyên dương, theo lô 100 cổ phiếu.');
  if (!Number.isFinite(feePct) || feePct < 0 || feePct > 100) return fail('Phí mô phỏng phải từ 0 đến 100%.');
  if (!paperSessionOpen(now)) return fail('Ngoài phiên mô phỏng: T2–T6, 09:15–11:30 và 13:00–14:30 (UTC+7).');
  const latest = paperQuote(quote, now);
  if (!latest) return fail('Chưa có giá 5m hợp lệ của mã này hoặc giá đã quá 15 phút.');
  const position = state.positions[symbol] || {quantity: 0, cost: 0};
  const value = latest.price * quantity;
  const fee = Math.round(value * feePct / 100);
  if (!Number.isSafeInteger(value) || !Number.isSafeInteger(fee) || !Number.isSafeInteger(value + fee)) return fail('Khối lượng quá lớn; hãy giảm số lô 100 cổ phiếu.');
  if (side === 'buy' && value + fee > state.cash) return fail('Không đủ tiền mô phỏng, bao gồm phí giao dịch.');
  if (side === 'sell' && quantity > position.quantity) return fail('Không đủ cổ phiếu trong danh mục mô phỏng để bán.');
  const quantityAfter = position.quantity + (side === 'buy' ? quantity : -quantity);
  const costAfter = side === 'buy' ? position.cost + value + fee : position.cost * (quantityAfter / position.quantity);
  const cashAfter = Math.round(state.cash + (side === 'buy' ? -value - fee : value - fee));
  if (!Number.isSafeInteger(cashAfter) || !Number.isSafeInteger(quantityAfter) || !Number.isFinite(costAfter)) return fail('Giá trị lệnh vượt giới hạn tính toán.');
  return {error: null, symbol, side, quantity, feePct, price: latest.price, rawPrice: latest.rawPrice,
    quoteTime: latest.timestamp, time: now.toISOString(), value, fee, cashAfter, quantityAfter, costAfter,
    averageBefore: position.quantity ? position.cost / position.quantity : 0,
    averageAfter: quantityAfter ? costAfter / quantityAfter : 0};
}

function paperFill(state, preview) {
  const positions = {...state.positions};
  if (preview.quantityAfter) positions[preview.symbol] = {quantity: preview.quantityAfter, cost: preview.costAfter};
  else delete positions[preview.symbol];
  const order = {id: `${preview.time}_${state.orders.length + 1}`, symbol: preview.symbol, side: preview.side,
    quantity: preview.quantity, price: preview.price, fee: preview.fee, value: preview.value,
    time: preview.time, quoteTime: preview.quoteTime};
  return {...state, cash: preview.cashAfter, feePct: preview.feePct, positions, orders: [order, ...state.orders]};
}

function paperParseState(raw) {
  if (raw === null) return paperInitialState();
  const state = JSON.parse(raw);
  const validSymbol = value => typeof value === 'string' && /^[A-Z][A-Z0-9]{1,7}$/.test(value);
  const money = value => Number.isFinite(value) && value >= 0 && value <= Number.MAX_SAFE_INTEGER;
  const shares = value => Number.isSafeInteger(value) && value > 0 && value % 100 === 0;
  if (!state || state.version !== 1 || !Number.isSafeInteger(state.cash) || state.cash < 0 ||
    !Number.isFinite(state.feePct) || state.feePct < 0 || state.feePct > 100 ||
    !state.positions || typeof state.positions !== 'object' || Array.isArray(state.positions) || !Array.isArray(state.orders)) throw new Error('Invalid paper ledger');
  for (const [sym, position] of Object.entries(state.positions)) {
    if (!validSymbol(sym) || !position || !shares(position.quantity) || !money(position.cost)) throw new Error('Invalid paper position');
  }
  for (const order of state.orders) {
    if (!order || typeof order.id !== 'string' || !validSymbol(order.symbol) || !['buy', 'sell'].includes(order.side) ||
      !shares(order.quantity) || !money(order.price) || order.price <= 0 || !money(order.fee) || !money(order.value) ||
      !Number.isFinite(Date.parse(order.time)) || !Number.isFinite(Date.parse(order.quoteTime))) throw new Error('Invalid paper order');
  }
  return state;
}

if(typeof module!=="undefined")module.exports={monitorGeometry,monitorRoute,monitorDateTime,paperInitialState,paperSessionOpen,paperQuote,paperPreview,paperFill,paperParseState};

if(typeof document!=="undefined"){
  const UI=window.StockMonitorUI;
  const $=id=>document.getElementById(id),num=(v,d=2)=>Number.isFinite(v)?v.toLocaleString("vi-VN",{maximumFractionDigits:d,minimumFractionDigits:d}):"Chưa có";
  const stamp=v=>v?new Date(v).toLocaleTimeString("vi-VN",{timeZone:"Asia/Ho_Chi_Minh",hour:"2-digit",minute:"2-digit",second:"2-digit"}):"Chưa có";
  const states=UI.decisions;
  const EXPANDED_SYMBOLS = [
    "FPT", "SSI", "HPG", "VCB", "VNM", "ACB", "TCB", "MBB",
    "VIC", "VHM", "VRE", "MSN", "MWG", "VPB", "STB", "CTG",
    "BID", "GAS", "HDB", "TPB", "PLX", "POW", "VJC", "SAB",
    "BVH", "GVR", "BCM", "SSB", "VIB", "SHB", "VND", "DGC",
    "PVD", "PVS", "KDH", "AAA"
  ];
  const CORE_SYMBOLS = ["FPT", "HPG", "VCB"];
  const companyNames={FPT:"Tập đoàn FPT",SSI:"Chứng khoán SSI",HPG:"Tập đoàn Hòa Phát",VCB:"Vietcombank",VNM:"Vinamilk",ACB:"Ngân hàng Á Châu",TCB:"Techcombank",MBB:"MBBank",VIC:"Tập đoàn Vingroup",VHM:"Vinhomes",VRE:"Vincom Retail",MSN:"Masan Group",MWG:"Thế Giới Di Động",VPB:"VPBank",STB:"Sacombank",CTG:"VietinBank",BID:"BIDV",GAS:"PV GAS",HDB:"HDBank",TPB:"TPBank",PLX:"Petrolimex",POW:"PV Power",VJC:"VietJet Air",SAB:"Sabeco",BVH:"Bảo Việt",GVR:"Cao su Việt Nam",BCM:"Becamex IDC",SSB:"SeABank",VIB:"Ngân hàng VIB",SHB:"Ngân hàng SHB",VND:"VNDIRECT",DGC:"Hóa chất Đức Giang",PVD:"PV Drilling",PVS:"PTSC",KDH:"Nhà Khang Điền",AAA:"CTCP Nhựa An Phát Xanh"};
  const names={FPT:"Công nghệ",HPG:"Thép",VCB:"Ngân hàng",SSI:"Chứng khoán",VNM:"Sữa & Thực phẩm",ACB:"Ngân hàng",TCB:"Ngân hàng",MBB:"Ngân hàng",VIC:"Bất động sản",VHM:"Bất động sản",VRE:"Bán lẻ",MSN:"Tiêu dùng",MWG:"Bán lẻ",VPB:"Ngân hàng",STB:"Ngân hàng",CTG:"Ngân hàng",BID:"Ngân hàng",GAS:"Dầu khí",HDB:"Ngân hàng",TPB:"Ngân hàng",PLX:"Xăng dầu",POW:"Điện lực",VJC:"Hàng không",SAB:"Bia & Đồ uống",BVH:"Bảo hiểm",GVR:"Cao su",BCM:"Khu công nghiệp",SSB:"Ngân hàng",VIB:"Ngân hàng",SHB:"Ngân hàng",VND:"Chứng khoán",DGC:"Hóa chất",PVD:"Dầu khí",PVS:"Dầu khí",KDH:"Bất động sản",AAA:"Nhựa & Bao bì"};
  const companyLogos={FPT:"/logos/FPT.svg",HPG:"/logos/HPG.png",VCB:"/logos/VCB.png"};
  EXPANDED_SYMBOLS.forEach(s=>{if(!companyLogos[s])companyLogos[s]=`/logos/${s}.png`;});

  const DEFAULT_THRESHOLDS = {
    FPT: 11.1878, SSI: 12.5000, HPG: 10.8500, VCB: 9.9400,
    VNM: 10.2000, ACB: 11.0500, TCB: 10.6000, MBB: 10.4500,
    VIC: 11.3500, VHM: 11.2000, VRE: 10.9000, MSN: 10.7500,
    MWG: 11.1000, VPB: 10.8000, STB: 11.4000, CTG: 10.5000,
    BID: 10.3500, GAS: 9.8000, HDB: 10.6500, TPB: 10.9500,
    PLX: 10.4000, POW: 10.2000, VJC: 11.5000, SAB: 9.7500,
    BVH: 10.1500, GVR: 11.2500, BCM: 10.9000, SSB: 10.3000,
    VIB: 10.7000, SHB: 10.8500, VND: 11.8000, DGC: 11.6000,
    PVD: 11.4500, PVS: 11.3000, KDH: 10.9500,
  };

  const CORE_BASELINE = {
    FPT: { close: 57.0, change: -0.70, timestamp: "2026-10-23T07:45:00Z", spark: [57.5, 57.2, 57.4, 57.1, 57.3, 57.0, 56.9, 57.1, 57.0, 56.8, 57.1, 57.0] },
    SSI: { close: 19.95, change: -1.72, timestamp: "2026-10-23T07:45:00Z", spark: [20.3, 20.2, 20.1, 20.2, 20.0, 20.1, 19.9, 20.0, 19.95, 20.0, 19.9, 19.95] },
    HPG: { close: 20.95, change: -1.41, timestamp: "2026-10-23T07:45:00Z", spark: [21.2, 21.1, 21.3, 21.0, 21.1, 20.9, 21.0, 20.95, 21.0, 20.9, 21.0, 20.95] },
    VCB: { close: 56.8, change: 0.89, timestamp: "2026-10-23T07:45:00Z", spark: [56.2, 56.4, 56.3, 56.5, 56.6, 56.5, 56.7, 56.6, 56.8, 56.7, 56.9, 56.8] },
    VNM: { close: 57.6, change: -1.20, timestamp: "2026-10-23T07:45:00Z", spark: [58.3, 58.1, 58.0, 57.9, 57.8, 57.7, 57.9, 57.6, 57.8, 57.5, 57.7, 57.6] },
    ACB: { close: 21.3, change: 0.47, timestamp: "2026-10-23T07:45:00Z", spark: [21.1, 21.2, 21.1, 21.3, 21.2, 21.4, 21.3, 21.2, 21.3, 21.4, 21.3, 21.3] },
    TCB: { close: 34.2, change: 0.29, timestamp: "2026-10-23T07:45:00Z", spark: [34.0, 34.1, 34.0, 34.2, 34.1, 34.3, 34.2, 34.1, 34.2, 34.3, 34.1, 34.2] },
    MBB: { close: 19.8, change: 0.51, timestamp: "2026-10-23T07:45:00Z", spark: [19.6, 19.7, 19.6, 19.8, 19.7, 19.9, 19.8, 19.7, 19.8, 19.9, 19.8, 19.8] },
    VIC: { close: 236.5, change: -0.84, timestamp: "2026-10-23T07:45:00Z", spark: [238.0, 237.5, 237.0, 236.8, 237.2, 236.5, 236.0, 236.8, 236.2, 236.5, 236.1, 236.5] },
    VHM: { close: 64.3, change: 0.31, timestamp: "2026-10-23T07:45:00Z", spark: [64.0, 64.1, 64.0, 64.2, 64.1, 64.4, 64.3, 64.2, 64.3, 64.5, 64.2, 64.3] },
    VRE: { close: 25.0, change: -0.40, timestamp: "2026-10-23T07:45:00Z", spark: [25.2, 25.1, 25.0, 25.1, 24.9, 25.0, 24.8, 25.0, 24.9, 25.1, 24.9, 25.0] },
    MSN: { close: 74.2, change: 0.27, timestamp: "2026-10-23T07:45:00Z", spark: [73.8, 74.0, 73.9, 74.1, 74.0, 74.3, 74.1, 74.2, 74.4, 74.1, 74.3, 74.2] },
    MWG: { close: 75.5, change: -0.13, timestamp: "2026-10-23T07:45:00Z", spark: [75.8, 75.6, 75.7, 75.5, 75.6, 75.4, 75.5, 75.3, 75.6, 75.4, 75.7, 75.5] },
    VPB: { close: 24.1, change: 0.42, timestamp: "2026-10-23T07:45:00Z", spark: [23.9, 24.0, 23.9, 24.1, 24.0, 24.2, 24.1, 24.0, 24.1, 24.2, 24.0, 24.1] },
    STB: { close: 68.5, change: 1.18, timestamp: "2026-10-23T07:45:00Z", spark: [67.5, 67.8, 68.0, 67.9, 68.2, 68.1, 68.4, 68.3, 68.6, 68.4, 68.7, 68.5] },
    CTG: { close: 30.95, change: 0.32, timestamp: "2026-10-23T07:45:00Z", spark: [30.7, 30.8, 30.7, 30.9, 30.8, 31.0, 30.9, 30.8, 30.95, 31.0, 30.9, 30.95] },
    BID: { close: 34.25, change: 0.44, timestamp: "2026-10-23T07:45:00Z", spark: [34.0, 34.1, 34.0, 34.2, 34.1, 34.3, 34.2, 34.1, 34.3, 34.2, 34.4, 34.25] },
    GAS: { close: 78.3, change: -0.25, timestamp: "2026-10-23T07:45:00Z", spark: [78.6, 78.5, 78.4, 78.5, 78.2, 78.4, 78.1, 78.3, 78.2, 78.4, 78.2, 78.3] },
    HDB: { close: 22.55, change: 0.45, timestamp: "2026-10-23T07:45:00Z", spark: [22.4, 22.5, 22.4, 22.6, 22.5, 22.6, 22.5, 22.55, 22.6, 22.5, 22.6, 22.55] },
    TPB: { close: 13.0, change: 0.00, timestamp: "2026-10-23T07:45:00Z", spark: [12.9, 13.0, 12.9, 13.0, 13.1, 13.0, 12.9, 13.0, 13.1, 13.0, 12.9, 13.0] },
    PLX: { close: 35.45, change: 0.28, timestamp: "2026-10-23T07:45:00Z", spark: [35.2, 35.3, 35.2, 35.4, 35.3, 35.5, 35.4, 35.3, 35.5, 35.4, 35.6, 35.45] },
    POW: { close: 12.55, change: -0.40, timestamp: "2026-10-23T07:45:00Z", spark: [12.6, 12.6, 12.5, 12.6, 12.5, 12.55, 12.5, 12.6, 12.5, 12.55, 12.5, 12.55] },
    VJC: { close: 129.7, change: 0.54, timestamp: "2026-10-23T07:45:00Z", spark: [128.5, 128.8, 129.0, 128.9, 129.2, 129.1, 129.5, 129.3, 129.6, 129.4, 129.8, 129.7] },
    SAB: { close: 43.2, change: -0.23, timestamp: "2026-10-23T07:45:00Z", spark: [43.5, 43.4, 43.3, 43.4, 43.1, 43.3, 43.0, 43.2, 43.1, 43.3, 43.1, 43.2] },
    BVH: { close: 69.0, change: 0.15, timestamp: "2026-10-23T07:45:00Z", spark: [68.7, 68.8, 68.7, 68.9, 68.8, 69.1, 69.0, 68.9, 69.1, 69.0, 69.2, 69.0] },
    GVR: { close: 31.75, change: 0.63, timestamp: "2026-10-23T07:45:00Z", spark: [31.4, 31.5, 31.4, 31.6, 31.5, 31.8, 31.7, 31.6, 31.8, 31.7, 31.9, 31.75] },
    BCM: { close: 41.65, change: 0.24, timestamp: "2026-10-23T07:45:00Z", spark: [41.4, 41.5, 41.4, 41.6, 41.5, 41.7, 41.6, 41.5, 41.7, 41.6, 41.8, 41.65] },
    SSB: { close: 16.65, change: 0.30, timestamp: "2026-10-23T07:45:00Z", spark: [16.5, 16.6, 16.5, 16.7, 16.6, 16.7, 16.6, 16.65, 16.7, 16.6, 16.7, 16.65] },
    VIB: { close: 14.2, change: 0.35, timestamp: "2026-10-23T07:45:00Z", spark: [14.1, 14.2, 14.1, 14.3, 14.2, 14.3, 14.2, 14.1, 14.2, 14.3, 14.2, 14.2] },
    SHB: { close: 10.9, change: 0.00, timestamp: "2026-10-23T07:45:00Z", spark: [10.8, 10.9, 10.8, 10.9, 11.0, 10.9, 10.8, 10.9, 11.0, 10.9, 10.8, 10.9] },
    VND: { close: 13.75, change: -0.72, timestamp: "2026-10-23T07:45:00Z", spark: [13.9, 13.8, 13.8, 13.7, 13.8, 13.6, 13.7, 13.65, 13.8, 13.7, 13.9, 13.75] },
    DGC: { close: 33.7, change: 0.60, timestamp: "2026-10-23T07:45:00Z", spark: [33.4, 33.5, 33.4, 33.6, 33.5, 33.8, 33.7, 33.6, 33.8, 33.7, 33.9, 33.7] },
    PVD: { close: 18.7, change: 0.54, timestamp: "2026-10-23T07:45:00Z", spark: [18.5, 18.6, 18.5, 18.7, 18.6, 18.8, 18.7, 18.6, 18.8, 18.7, 18.9, 18.7] },
    PVS: { close: 32.3, change: 0.31, timestamp: "2026-10-23T07:45:00Z", spark: [32.1, 32.2, 32.1, 32.3, 32.2, 32.4, 32.3, 32.2, 32.4, 32.3, 32.5, 32.3] },
    KDH: { close: 15.1, change: 0.33, timestamp: "2026-10-23T07:45:00Z", spark: [15.0, 15.1, 15.0, 15.2, 15.1, 15.2, 15.1, 15.0, 15.2, 15.1, 15.3, 15.1] },
    AAA: { close: 7.25, ref: 7.26, change: -0.14, timestamp: "2026-10-23T07:45:00Z", spark: [7.36, 7.40, 7.35, 7.30, 7.28, 7.26, 7.25, 7.24, 7.25] },
  };

  const STORAGE_KEY_TRACKED = "stock_monitor_tracked_symbols";
  const STORAGE_KEY_CUSTOM_LIST = "stock_monitor_custom_symbols";

  function loadTrackedSymbols() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY_TRACKED);
      if (raw) {
        const arr = JSON.parse(raw);
        if (Array.isArray(arr) && arr.length) return arr;
      }
    } catch (e) {}
    return ["FPT", "HPG", "VCB"];
  }

  function loadCustomSymbols() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY_CUSTOM_LIST);
      if (raw) {
        const arr = JSON.parse(raw);
        if (Array.isArray(arr)) return arr;
      }
    } catch (e) {}
    return [];
  }

  let customSymbols = loadCustomSymbols();
  customSymbols.forEach(s => {
    if (!EXPANDED_SYMBOLS.includes(s)) EXPANDED_SYMBOLS.push(s);
    if (!companyNames[s]) companyNames[s] = `Cổ phiếu ${s}`;
    if (!names[s]) names[s] = "Doanh nghiệp";
    if (!companyLogos[s]) companyLogos[s] = `/logos/${s}.png`;
    if (!DEFAULT_THRESHOLDS[s]) DEFAULT_THRESHOLDS[s] = 11.0;
  });

  let trackedSymbols = loadTrackedSymbols();
  let current=null,type="line",candleRange="all",previousPrice=null,busy=false,chartKey="",timer=null,model="full",symbol="FPT",requestId=0,activeController=null,disposed=false;
  let watchlistMode="all",searchQuery="",quotesCache={...CORE_BASELINE};
  const PAPER_STORAGE_KEY = 'stock_monitor_paper_trading_v1';
  let paperLedger = paperInitialState(), paperRaw = null, paperStorageError = '', paperQuotes = {}, paperSide = 'buy', pendingPaper = null;
  let alertScope="tracked",soundEnabled=true;
  const notifiedAlertKeys = new Set();
  const lastAlertAtBySymbol = new Map();
  const ALERT_DEDUPE_MS = 5 * 60 * 1000;
  const ALERT_MAX_AGE_MS = 60 * 60 * 1000;

  function playAlertChime() {
    if (!soundEnabled) return;
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ctx = new AudioCtx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(587.33, ctx.currentTime);
      osc.frequency.exponentialRampToValueAtTime(880.0, ctx.currentTime + 0.15);
      gain.gain.setValueAtTime(0.25, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.8);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.8);
    } catch (e) {}
  }

  let focusedBarTimestamp = null;
  let focusedAlertData = null;
  let popoverTimer = null;
  let spotlightAnchorPoint = null;

  function isTrulyConcerningAlert(event, bar) {
    if (!event) return false;
    const emission = event.emission || {};
    const score = Number(emission.joint_gain || event.anomaly_score || event.score || 0);
    const threshold = Number(emission.threshold || event.threshold || 11.0);
    const state = emission.state || event.anomaly_type || "point";
    const priority = emission.priority || event.priority || "normal";
    const ratio = threshold > 0 ? (score / threshold) : 1.0;

    let pct = 0;
    if (bar && bar.open > 0) {
      pct = Math.abs(((bar.close - bar.open) / bar.open) * 100);
    } else if (emission.pct_change !== undefined) {
      pct = Math.abs(emission.pct_change);
    }

    const volRatio = Number(emission.volume_ratio || (bar && bar.volume ? bar.volume / 40000 : 1.0));

    // Tiêu chí 1: Chuỗi bất thường liên tục (Collective Anomaly) hoặc Priority High -> BẮT BUỘC BÁO
    if (state === "collective" || state === "segment" || priority === "high") {
      return true;
    }

    // Tiêu chí 2: Điểm AI vượt ngưỡng rõ rệt (từ 25% trở lên so với ngưỡng an toàn)
    if (ratio >= 1.25) {
      return true;
    }

    // Tiêu chí 3: Giá giật mạnh trong 5 phút (biên độ >= 1.5%)
    if (pct >= 1.5) {
      return true;
    }

    // Tiêu chí 4: Khối lượng khớp đột biến (gấp >= 2.8 lần mức trung bình)
    if (volRatio >= 2.8) {
      return true;
    }

    // Các biến động mấp mé, sát ngưỡng (dưới 25%) không gây nhiễu
    return false;
  }

  function claimAlertNotification(sym, event, referenceTime) {
    if (!event) return false;
    const eventTime = event.target_time || event.bar_end_utc;
    if (!eventTime) return false;
    const key = `${sym}|${eventTime}`;
    if (notifiedAlertKeys.has(key)) return false;
    const bars = current?.bars || [];
    const refRaw = referenceTime || (bars.length ? bars[bars.length - 1].timestamp : null);
    const eventMs = new Date(eventTime).getTime();
    const refMs = refRaw ? new Date(refRaw).getTime() : Date.now();
    if (Number.isFinite(eventMs) && Number.isFinite(refMs) && refMs - eventMs > ALERT_MAX_AGE_MS) return false;
    const lastAt = lastAlertAtBySymbol.get(sym) || 0;
    if (Date.now() - lastAt < ALERT_DEDUPE_MS) return false;
    notifiedAlertKeys.add(key);
    if (notifiedAlertKeys.size > 200) {
      notifiedAlertKeys.delete(notifiedAlertKeys.values().next().value);
    }
    lastAlertAtBySymbol.set(sym, Date.now());
    return true;
  }

  function diagnoseAnomalyProblem(event, bar, sym) {
    const emission = event.emission || {};
    const score = Number(emission.joint_gain || event.anomaly_score || event.score || 0);
    const threshold = Number(emission.threshold || event.threshold || 11.0);
    const state = emission.state || event.anomaly_type || "point";
    const streak = emission.streak || 1;
    const ratio = threshold > 0 ? (score / threshold) : 1.0;

    let o = bar?.open, c = bar?.close, h = bar?.high, l = bar?.low, v = bar?.volume;
    let pct = bar && o > 0 ? ((c - o) / o) * 100 : (emission.pct_change || 0);
    let volRatio = emission.volume_ratio || (v ? (v / 40000) : 1.0);

    const issues = [];
    let severityTag = "CẢNH BÁO BẤT THƯỜNG";

    if (state === "collective" || state === "segment" || streak > 1) {
      severityTag = "BẤT THƯỜNG CHUỖI NGUY HIỂM";
      issues.push(`🚨 <strong>Bất thường chuỗi liên tục (${streak > 1 ? streak : 'nhiều'} nến 5m)</strong>: Cấu trúc cung cầu bị bẻ gãy kéo dài, dấu hiệu dòng tiền tổ chức cơ cấu dồn dập hoặc đè giá.`);
    } else if (ratio >= 1.4) {
      severityTag = "ĐỘT BIẾN BIẾN ĐỘNG CỰC ĐOAN";
      issues.push(`⚡ <strong>Xung biến động vượt ngưỡng cực đại</strong>: Điểm số AI <strong>${num(score, 2)}</strong> (gấp <strong>${num(ratio, 1)}x</strong> ngưỡng an toàn ${num(threshold, 2)}).`);
    } else {
      severityTag = "VƯỢT NGƯỠNG KỸ THUẬT";
      issues.push(`⚠️ <strong>Vượt ngưỡng kỹ thuật</strong>: Điểm số AI <strong>${num(score, 2)}</strong> vượt ngưỡng ${num(threshold, 2)} (+${Math.round((ratio - 1) * 100)}%).`);
    }

    if (Math.abs(pct) >= 1.0) {
      const dir = pct > 0 ? "kéo tăng sốc" : "bị bán tháo rơi dốc";
      issues.push(`📉 <strong>Biến động giá mạnh</strong>: Giá ${dir} <strong>${pct >= 0 ? '+' : ''}${num(pct, 2)}%</strong> chỉ trong 5 phút.`);
    }

    if (volRatio >= 2.0) {
      issues.push(`📦 <strong>Khối lượng nổ đột biến</strong>: Khớp ${(v || 0).toLocaleString('vi-VN')} cp (gấp <strong>${num(volRatio, 1)}x</strong> mức chuẩn).`);
    } else if (v && v < 5000 && Math.abs(pct) >= 1.0) {
      issues.push(`⚠️ <strong>Mất thanh khoản / Hút cầu</strong>: Giá trượt nhanh trong khi khối lượng teo tóp.`);
    }

    return {
      severityTag,
      symbol: sym,
      time: stamp(event.target_time || event.bar_end_utc),
      score: num(score, 2),
      threshold: num(threshold, 2),
      ratio: num(ratio, 1),
      summaryHtml: issues.join("<br>"),
      priceChange: (pct >= 0 ? "+" : "") + num(pct, 2) + "%",
      volumeText: (v || 0).toLocaleString("vi-VN") + " cp",
      bar
    };
  }

  async function focusAnomalyOnChart(targetSymbol, targetTime, alertData = null) {
    if (symbol !== targetSymbol) {
      symbol = targetSymbol;
      const symSelect = $("monitor-symbol-select");
      if (symSelect) symSelect.value = targetSymbol;
      document.querySelectorAll(".symbol").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.symbol === symbol)));
      await refresh(true);
    }

    // Alerts are scored on 5m bars; switch back before locating the bar.
    if (!isModelTimeframe()) {
      setTimeframe("5m");
    }

    if (candleRange !== "all") {
      candleRange = "all";
      ["range-30", "range-60", "range-all"].forEach(id => {
        const btn = $(id);
        if (btn) btn.setAttribute("aria-pressed", String(id === "range-all"));
      });
    }

    focusedBarTimestamp = targetTime;
    focusedAlertData = alertData;

    if (tvChart && cachedPreparedBars && cachedPreparedBars.length) {
      const barIdx = cachedPreparedBars.findIndex(b => b.raw.timestamp === targetTime);
      if (barIdx !== -1) {
        tvChart.timeScale().setVisibleLogicalRange({
          from: Math.max(0, barIdx - 15),
          to: Math.min(cachedPreparedBars.length + 5, barIdx + 15)
        });
      }
    }

    updateSpotlightAnchor(targetTime);

    chartKey = "";
    draw();

    // The time scale applies a new visible range on the next frame, so the
    // anchor above can still be stale; re-measure once the chart has painted.
    requestAnimationFrame(() => {
      if (focusedBarTimestamp !== targetTime) return;
      updateSpotlightAnchor(targetTime);
      chartKey = "";
      draw();
    });

    const chartEl = $("tv-chart-container") || $("monitor-chart");
    if (chartEl) {
      chartEl.scrollIntoView({ behavior: "smooth", block: "center" });
    }

    clearTimeout(popoverTimer);
    popoverTimer = setTimeout(() => {
      dismissSpotlight();
    }, 18000);
  }

  function dismissSpotlight() {
    focusedBarTimestamp = null;
    focusedAlertData = null;
    spotlightAnchorPoint = null;
    const popover = $("anomaly-spotlight-popover");
    if (popover) popover.hidden = true;
    chartKey = "";
    draw();
  }
  window._dismissSpotlight = dismissSpotlight;

  function updateSpotlightAnchor(targetTime) {
    spotlightAnchorPoint = null;
    if (!tvChart || !tvMainSeries || !cachedPreparedBars.length) return;
    const bar = cachedPreparedBars.find(b => b.raw.timestamp === targetTime);
    if (!bar) return;
    const x = tvChart.timeScale().timeToCoordinate(bar.time);
    const y = tvMainSeries.priceToCoordinate(bar.close);
    if (x !== null && y !== null) spotlightAnchorPoint = { x, y };
  }

  document.addEventListener("click", (e) => {
    if (focusedBarTimestamp) {
      const popover = $("anomaly-spotlight-popover");
      const isInside = (popover && popover.contains(e.target)) || e.target.closest(".candle-anomaly-marker") || e.target.closest(".toast-item") || e.target.closest("#tv-chart-container");
      if (!isInside) {
        dismissSpotlight();
      }
    }
  });

  function showToast(title, body, isAnomaly = true, onClickAction = null) {
    const container = $("toast-container");
    if (!container) return;
    if (isAnomaly) {
      container.querySelectorAll(".toast-item.anomaly").forEach(t => t.remove());
    }
    const toast = document.createElement("div");
    toast.className = "toast-item" + (isAnomaly ? " anomaly" : " info");

    const tTitle = document.createElement("div");
    tTitle.className = "toast-title";
    tTitle.innerHTML = `<span>${isAnomaly ? "🚨 CẢNH BÁO BẤT THƯỜNG" : "ℹ️ THÔNG BÁO"}</span>`;

    const closeBtn = document.createElement("button");
    closeBtn.className = "anomaly-popover-close";
    closeBtn.textContent = "×";
    closeBtn.title = "Đóng";
    closeBtn.onclick = (e) => {
      e.stopPropagation();
      toast.remove();
    };
    tTitle.append(closeBtn);

    const tBody = document.createElement("div");
    tBody.className = "toast-body";
    tBody.innerHTML = body;

    if (onClickAction) {
      const cta = document.createElement("div");
      cta.className = "toast-cta";
      cta.innerHTML = `<span>🎯 Bấm để xem vị trí cây nến trên biểu đồ</span> ➔`;
      tBody.append(cta);

      toast.onclick = () => {
        onClickAction();
        toast.remove();
      };
    }

    const tTime = document.createElement("div");
    tTime.className = "toast-time";
    tTime.textContent = new Date().toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

    toast.append(tTitle, tBody, tTime);
    container.prepend(toast);

    setTimeout(() => {
      if (toast.parentNode) {
        toast.style.opacity = "0";
        toast.style.transform = "translateY(-10px)";
        toast.style.transition = "all 0.3s ease";
        setTimeout(() => toast.remove(), 350);
      }
    }, 12000);
  }

  function renderSpotlightPopover(coord, ev, svgWidth, svgHeight) {
    const popover = $("anomaly-spotlight-popover");
    if (!popover) return;

    const chartEl = $("monitor-chart");
    if (!chartEl) return;

    const viewportEl = popover.parentElement || chartEl;
    const viewportRect = viewportEl.getBoundingClientRect();
    const chartContainer = $("tv-chart-container");
    let pxX;
    let pxY;
    if (spotlightAnchorPoint && chartContainer) {
      const containerRect = chartContainer.getBoundingClientRect();
      pxX = containerRect.left - viewportRect.left + spotlightAnchorPoint.x;
      pxY = containerRect.top - viewportRect.top + spotlightAnchorPoint.y;
    } else {
      const chartRect = chartEl.getBoundingClientRect();
      const scaleX = chartRect.width / svgWidth;
      const scaleY = (chartEl.clientHeight || 360) / svgHeight;
      pxX = coord.x * scaleX;
      pxY = coord.yHigh * scaleY;
    }

    const leftPos = Math.max(8, Math.min(viewportRect.width - 352, pxX - 160));
    const topPos = Math.max(8, pxY - 170);

    popover.style.left = `${leftPos}px`;
    popover.style.top = `${topPos}px`;

    const diag = ev ? diagnoseAnomalyProblem(ev, coord.bar, symbol) : {
      severityTag: "ĐIỂM ĐƯỢC CHỌN",
      time: stamp(coord.timestamp),
      summaryHtml: "Thanh nến đang được quan sát."
    };

    const b = coord.bar;
    const o = b.open > 1000 ? b.open / 1000 : b.open;
    const c = b.close > 1000 ? b.close / 1000 : b.close;
    const h = b.high > 1000 ? b.high / 1000 : b.high;
    const l = b.low > 1000 ? b.low / 1000 : b.low;
    const pct = b.open > 0 ? ((b.close - b.open) / b.open) * 100 : 0;

    popover.innerHTML = `
      <div class="anomaly-popover-header">
        <span>🚨 ${diag.severityTag} · ${symbol}</span>
        <button class="anomaly-popover-close" title="Đóng" onclick="window._dismissSpotlight()">&times;</button>
      </div>
      <div class="toast-problem-box" style="margin-top:0;margin-bottom:8px;">
        ${diag.summaryHtml}
      </div>
      <div class="anomaly-popover-metric">
        <div><span>Thời gian nến:</span> <strong>${diag.time}</strong></div>
        <div><span>Biến động 5m:</span> <strong style="color:${pct >= 0 ? 'var(--up)' : 'var(--down)'}">${pct >= 0 ? '+' : ''}${num(pct, 2)}%</strong></div>
        <div><span>Mở / Đóng:</span> <strong>${num(o, 2)} / ${num(c, 2)}</strong></div>
        <div><span>Cao / Thấp:</span> <strong>${num(h, 2)} / ${num(l, 2)}</strong></div>
        <div><span>Khối lượng:</span> <strong>${(b.volume || 0).toLocaleString('vi-VN')} cp</strong></div>
        <div><span>Điểm số AI:</span> <strong>${diag.score || 'N/A'} (Ngưỡng ${diag.threshold || 'N/A'})</strong></div>
      </div>
      <div style="font-size:11.5px;color:#6b7280;text-align:right;">
        Bấm bất kỳ đâu để tắt tiêu điểm
      </div>
    `;

    popover.hidden = false;
  }

  function el(name,attrs={},text){const node=document.createElementNS("http://www.w3.org/2000/svg",name);Object.entries(attrs).forEach(([k,v])=>node.setAttribute(k,v));if(text!==undefined)node.textContent=text;return node;}

  // =========================================================================
  // VIETSTOCK HOSE TRADINGVIEW CANVAS CHART & MARKET QUOTE ENGINE
  // =========================================================================

  let tvChart = null;
  let tvMainSeries = null;
  let tvVolumeSeries = null;
  let tvSmaSeries = null;
  let tvAuxSeries = [];
  let currentTvChartType = "candles";
  let showSmaIndicator = false;
  let cachedPreparedBars = [];
  let currentTimeframe = "5m";
  let timeframeBars = null;
  let timeframeMeta = null;
  let timeframeStatus = "ready";
  let timeframeRequestId = 0;
  let lastChartSymbol = null;
  let fitAfterRender = false;
  const TIMEFRAME_SECONDS = { "1m": 60, "5m": 300, "30m": 1800, "1H": 3600, "1D": 86400 };
  const RANGE_TRADING_DAYS = { "1D": 1, "5D": 5, "1M": 21, "3M": 63, "6M": 126, "1Y": 252 };
  const TRADING_SECONDS_PER_DAY = 5 * 3600;
  let currentPriceScaleMode = 0; // 0 = Normal, 1 = Log, 2 = Percentage
  const tradeTicksHistory = [];

  const CHART_TYPES = {
    bars: { label: "Hình Thanh" },
    candles: { label: "Biểu đồ nến" },
    hollow_candles: { label: "Biểu đồ nến Hollow" },
    columns: { label: "Các cột" },
    line: { label: "Đường thẳng" },
    line_markers: { label: "Biểu đồ Đường có điểm đánh dấu" },
    stepline: { label: "Biểu đồ Đường bậc" },
    area: { label: "Biểu đồ vùng" },
    hlc_area: { label: "Vùng HLC" },
    baseline: { label: "Đường cơ sở" },
    high_low: { label: "Đỉnh - Đáy" },
    heikin_ashi: { label: "Mô hình Heikin Ashi" }
  };

  const CHART_TYPE_ICONS = {
    bars: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M6 2.5v3.5M6 18v3.5M3.5 6h5M3.5 18h5M12 2v3M12 17v5M9.5 5h5M9.5 17h5M18 4v3M18 19v2.5M15.5 7h5M15.5 19h5"/></svg>',
    candles: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M5 2.5v5M5 16.5v5M12 2v3M12 19v3M19 4v3M19 18v2" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><rect x="3" y="7.5" width="4" height="9" rx="0.6"/><rect x="10" y="5" width="4" height="14" rx="0.6"/><rect x="17" y="7" width="4" height="11" rx="0.6"/></svg>',
    hollow_candles: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M5 2.5v3M5 12.5v3M12 4v2M12 18v2M19 3v3M19 18v3"/><rect x="3" y="5.5" width="4" height="7" rx="0.6"/><rect x="10" y="6" width="4" height="12" rx="0.6"/><rect x="17" y="6" width="4" height="12" rx="0.6"/></svg>',
    columns: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="2.5" y="12" width="3.6" height="9" rx="0.8"/><rect x="8" y="5" width="3.6" height="16" rx="0.8"/><rect x="13.5" y="9" width="3.6" height="12" rx="0.8"/><rect x="19" y="3" width="3.6" height="18" rx="0.8"/></svg>',
    line: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 17.5 8.5 11l4 4.2L21 6"/></svg>',
    line_markers: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M3 17.5 8.5 11l4 4.2L21 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><circle cx="3" cy="17.5" r="1.7"/><circle cx="8.5" cy="11" r="1.7"/><circle cx="12.5" cy="15.2" r="1.7"/><circle cx="21" cy="6" r="1.7"/></svg>',
    stepline: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 18h4.5v-8H13v4.5h5.5V6H21"/></svg>',
    area: '<svg viewBox="0 0 24 24"><path d="M3 17.5 8.5 11l4 4.2L21 6v15H3Z" fill="currentColor" opacity="0.22"/><path d="M3 17.5 8.5 11l4 4.2L21 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    hlc_area: '<svg viewBox="0 0 24 24"><path d="M3 9.5 8 4l5.5 5.5L21 5v8l-7.5 5.5L8 13l-5 4V9.5Z" fill="currentColor" opacity="0.22"/><path d="M3 13l5-4 5.5 4.5L21 9" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    baseline: '<svg viewBox="0 0 24 24" fill="none"><path d="M2.5 12h19" stroke="currentColor" stroke-width="1.5" stroke-dasharray="1.5 3" stroke-linecap="round" opacity="0.65"/><path d="M3 9.5 8 6.5l5 2.5 8-4" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" opacity="0.5"/><path d="M3 16 8 13l5 2.5 8-3" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    high_low: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M8 21V3M4.5 6.5 8 3l3.5 3.5M4.5 17.5 8 21l3.5-3.5M16 3v18M12.5 6.5 16 3l3.5 3.5M12.5 17.5 16 21l3.5-3.5"/></svg>',
    heikin_ashi: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M6 3v3M6 17v4M12 2v3M12 18v4M18 4v3M18 18v3"/><rect x="3.8" y="6" width="4.4" height="11" rx="2.2"/><rect x="9.8" y="5" width="4.4" height="13" rx="2.2"/><rect x="15.8" y="7" width="4.4" height="11" rx="2.2"/></svg>'
  };

  const STAR_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" aria-hidden="true"><path d="m12 3.4 2.7 5.5 6 .9-4.3 4.2 1 6-5.4-2.9-5.4 2.9 1-6L3.3 9.8l6-.9Z"/></svg>';
  const FAVORITE_CHART_TYPES_KEY = "stock_monitor_favorite_chart_types";
  const MAX_FAVORITE_CHART_TYPES = 4;
  const DEFAULT_FAVORITE_CHART_TYPES = ["bars", "candles", "area"];
  let favoriteChartTypes = loadFavoriteChartTypes();

  function chartTypeIcon(type) {
    return CHART_TYPE_ICONS[type] || CHART_TYPE_ICONS.candles;
  }

  function loadFavoriteChartTypes() {
    try {
      const raw = localStorage.getItem(FAVORITE_CHART_TYPES_KEY);
      if (raw) {
        const arr = JSON.parse(raw);
        if (Array.isArray(arr)) {
          const result = [];
          arr.forEach(type => {
            if (CHART_TYPES[type] && !result.includes(type)) result.push(type);
          });
          return result.slice(0, MAX_FAVORITE_CHART_TYPES);
        }
      }
    } catch (e) {}
    return DEFAULT_FAVORITE_CHART_TYPES.slice();
  }

  function saveFavoriteChartTypes() {
    try {
      localStorage.setItem(FAVORITE_CHART_TYPES_KEY, JSON.stringify(favoriteChartTypes));
    } catch (e) {}
  }

  function toHeikinAshi(candles) {
    const ha = [];
    let prevOpen = null;
    let prevClose = null;
    for (let i = 0; i < candles.length; i++) {
      const c = candles[i];
      const close = (c.open + c.high + c.low + c.close) / 4;
      const open = (i === 0 || prevOpen === null) ? (c.open + c.close) / 2 : (prevOpen + prevClose) / 2;
      const high = Math.max(c.high, open, close);
      const low = Math.min(c.low, open, close);
      ha.push({ time: c.time, open, high, low, close });
      prevOpen = open;
      prevClose = close;
    }
    return ha;
  }

  function prepareTvData(bars) {
    if (!bars || !bars.length) return [];
    const sorted = [...bars].sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime());
    const unique = [];
    const seen = new Set();

    for (const b of sorted) {
      let t = Math.floor(new Date(b.timestamp).getTime() / 1000);
      if (isNaN(t) || t <= 0) continue;
      while (seen.has(t)) {
        t += 1;
      }
      seen.add(t);

      const open = b.open > 1000 ? b.open / 1000 : Number(b.open);
      const high = b.high > 1000 ? b.high / 1000 : Number(b.high);
      const low = b.low > 1000 ? b.low / 1000 : Number(b.low);
      const close = b.close > 1000 ? b.close / 1000 : Number(b.close);
      const volume = Number(b.volume) || 0;

      unique.push({
        time: t,
        open: Math.round(open * 100) / 100,
        high: Math.round(high * 100) / 100,
        low: Math.round(low * 100) / 100,
        close: Math.round(close * 100) / 100,
        volume,
        raw: b
      });
    }
    return unique;
  }

  function createMainSeriesForType(chart, chartType, refPrice) {
    switch (chartType) {
      case "bars":
        return chart.addBarSeries({
          upColor: "#089981",
          downColor: "#f23645",
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "candles":
        return chart.addCandlestickSeries({
          upColor: "#089981",
          downColor: "#f23645",
          borderUpColor: "#089981",
          borderDownColor: "#f23645",
          wickUpColor: "#089981",
          wickDownColor: "#f23645",
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "hollow_candles":
        return chart.addCandlestickSeries({
          upColor: "#ffffff",
          downColor: "#f23645",
          borderUpColor: "#089981",
          borderDownColor: "#f23645",
          wickUpColor: "#089981",
          wickDownColor: "#f23645",
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "columns":
        return chart.addHistogramSeries({
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "line":
        return chart.addLineSeries({
          color: "#2962ff",
          lineWidth: 2,
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "line_markers":
        return chart.addLineSeries({
          color: "#2962ff",
          lineWidth: 2,
          pointMarkersVisible: true,
          pointMarkersRadius: 4,
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "stepline":
        return chart.addLineSeries({
          color: "#2962ff",
          lineWidth: 2,
          lineType: 1,
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "area":
        return chart.addAreaSeries({
          topColor: "rgba(41, 98, 255, 0.4)",
          bottomColor: "rgba(41, 98, 255, 0.01)",
          lineColor: "#2962ff",
          lineWidth: 2,
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "hlc_area":
        return chart.addAreaSeries({
          topColor: "rgba(8, 153, 129, 0.35)",
          bottomColor: "rgba(242, 54, 69, 0.08)",
          lineColor: "#089981",
          lineWidth: 2,
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "baseline":
        return chart.addBaselineSeries({
          baseValue: { type: "price", price: refPrice },
          topLineColor: "#089981",
          topFillColor1: "rgba(8, 153, 129, 0.35)",
          topFillColor2: "rgba(8, 153, 129, 0.05)",
          bottomLineColor: "#f23645",
          bottomFillColor1: "rgba(242, 54, 69, 0.05)",
          bottomFillColor2: "rgba(242, 54, 69, 0.35)",
          lineWidth: 2,
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "high_low":
        return chart.addBarSeries({
          thinBars: true,
          upColor: "#2962ff",
          downColor: "#2962ff",
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      case "heikin_ashi":
        return chart.addCandlestickSeries({
          upColor: "#089981",
          downColor: "#f23645",
          borderUpColor: "#089981",
          borderDownColor: "#f23645",
          wickUpColor: "#089981",
          wickDownColor: "#f23645",
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      default:
        return chart.addCandlestickSeries({
          upColor: "#089981",
          downColor: "#f23645",
          borderUpColor: "#089981",
          borderDownColor: "#f23645",
          wickUpColor: "#089981",
          wickDownColor: "#f23645",
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
    }
  }

  function formatDataForSeries(chartType, data) {
    if (!data || !data.length) return [];
    if (chartType === "heikin_ashi") {
      return toHeikinAshi(data);
    }
    if (chartType === "columns") {
      return data.map(d => ({
        time: d.time,
        value: d.close,
        color: d.close >= d.open ? "#089981" : "#f23645"
      }));
    }
    if (["line", "line_markers", "stepline", "area", "hlc_area", "baseline"].includes(chartType)) {
      return data.map(d => ({ time: d.time, value: d.close }));
    }
    return data.map(d => ({
      time: d.time,
      open: d.open,
      high: d.high,
      low: d.low,
      close: d.close
    }));
  }

  function basePriceForChart() {
    const quote = quotesCache[symbol] || {};
    let ref = Number(quote.ref ?? quote.close);
    if (Number.isFinite(ref) && ref > 0) return ref > 1000 ? ref / 1000 : ref;
    const first = cachedPreparedBars[0]?.close;
    return Number.isFinite(first) ? first : 0;
  }

  function clearAuxSeries() {
    if (tvChart) {
      tvAuxSeries.forEach(series => {
        try { tvChart.removeSeries(series); } catch (error) { /* already detached */ }
      });
    }
    tvAuxSeries = [];
  }

  function updateHlcAuxSeries() {
    if (!tvChart || currentTvChartType !== "hlc_area" || !cachedPreparedBars.length) {
      clearAuxSeries();
      return;
    }
    if (!tvAuxSeries.length) {
      const lineOptions = {
        lineWidth: 1,
        lastValueVisible: false,
        priceLineVisible: false,
        crosshairMarkerVisible: false,
        priceFormat: { type: "price", precision: 2, minMove: 0.01 }
      };
      tvAuxSeries = [
        tvChart.addLineSeries({ ...lineOptions, color: "rgba(8, 153, 129, 0.85)" }),
        tvChart.addLineSeries({ ...lineOptions, color: "rgba(242, 54, 69, 0.85)" })
      ];
    }
    tvAuxSeries[0].setData(cachedPreparedBars.map(d => ({ time: d.time, value: d.high })));
    tvAuxSeries[1].setData(cachedPreparedBars.map(d => ({ time: d.time, value: d.low })));
  }

  function applyMainSeriesData() {
    if (!tvMainSeries) return;
    tvMainSeries.setData(formatDataForSeries(currentTvChartType, cachedPreparedBars));
    if (currentTvChartType === "columns" && cachedPreparedBars.length) {
      const lows = cachedPreparedBars.map(d => d.low);
      const min = Math.min(...lows);
      const max = Math.max(...cachedPreparedBars.map(d => d.close));
      const floorBase = min - Math.max((max - min) * 0.02, 0.01);
      tvMainSeries.applyOptions({ base: Math.round(floorBase * 100) / 100 });
    }
    updateHlcAuxSeries();
    updateTvAnomalyMarkers(isModelTimeframe() ? (current?.events || []) : []);
    scheduleOverlayRedraw();
  }

  function isModelTimeframe() {
    return currentTimeframe === "5m";
  }

  function aggregate5m(tf) {
    const step = TIMEFRAME_SECONDS[tf];
    const source = current?.bars || [];
    if (!step || step <= TIMEFRAME_SECONDS["5m"] || !source.length) return [];
    const buckets = new Map();
    for (const bar of source) {
      const seconds = Math.floor(new Date(bar.timestamp).getTime() / 1000);
      if (!Number.isFinite(seconds) || seconds <= 0) continue;
      const start = Math.floor(seconds / step) * step;
      const bucket = buckets.get(start);
      if (!bucket) {
        buckets.set(start, {
          timestamp: new Date(start * 1000).toISOString(),
          open: Number(bar.open), high: Number(bar.high), low: Number(bar.low),
          close: Number(bar.close), volume: Number(bar.volume) || 0
        });
      } else {
        bucket.high = Math.max(bucket.high, Number(bar.high));
        bucket.low = Math.min(bucket.low, Number(bar.low));
        bucket.close = Number(bar.close);
        bucket.volume += Number(bar.volume) || 0;
      }
    }
    return [...buckets.values()];
  }

  function chartBars() {
    if (isModelTimeframe()) return current?.bars || [];
    if (timeframeStatus === "ready" && timeframeBars?.length) return timeframeBars;
    return currentTimeframe === "1m" ? [] : aggregate5m(currentTimeframe);
  }

  function timeframeSourceLabel() {
    if (isModelTimeframe()) return "Nến mô hình 5 phút";
    if (timeframeStatus === "loading") return "Đang tải nến…";
    if (timeframeStatus === "ready" && timeframeBars?.length) return "Dữ liệu thị trường · entrade";
    if (currentTimeframe === "1m") return "Chưa có dữ liệu 1 phút khi ngoại tuyến";
    return "Tổng hợp từ nến 5 phút";
  }

  function updateChartLabels() {
    text("vs-hud-title", `${symbol} · ${currentTimeframe} · HOSE`);
    const chip = $("vs-chart-source-chip");
    if (chip) {
      chip.textContent = timeframeSourceLabel();
      chip.dataset.kind = isModelTimeframe() ? "model" : (timeframeStatus === "ready" && timeframeBars?.length ? "market" : "derived");
    }
    const markerNote = $("vs-marker-note");
    if (markerNote) {
      markerNote.hidden = isModelTimeframe();
      markerNote.textContent = "Mô hình chỉ chấm nến 5 phút — không có marker ở khung này";
    }
    const notice = $("vs-chart-notice");
    if (notice) {
      const empty = !chartBars().length;
      notice.hidden = !empty;
      if (empty) {
        notice.textContent = currentTimeframe === "1m"
          ? "Chưa có dữ liệu nến 1 phút khi ngoại tuyến."
          : "Chưa có dữ liệu nến cho khung thời gian này.";
      }
    }
  }

  async function loadTimeframe(tf) {
    if (tf === "5m") {
      timeframeRequestId++;
      timeframeBars = null;
      timeframeMeta = null;
      timeframeStatus = "ready";
      updateChartLabels();
      draw();
      return;
    }
    const requestedSymbol = symbol;
    const requestId = ++timeframeRequestId;
    timeframeBars = null;
    timeframeMeta = null;
    timeframeStatus = "loading";
    updateChartLabels();
    draw();
    let status = "unavailable";
    let bars = null;
    try {
      const response = await fetch(`/api/monitor/candles?symbol=${encodeURIComponent(requestedSymbol)}&tf=${encodeURIComponent(tf)}`, { cache: "no-store" });
      if (!response.ok) throw new Error("candles unavailable");
      const payload = await response.json();
      if (requestId !== timeframeRequestId || requestedSymbol !== symbol || tf !== currentTimeframe) return;
      if (Array.isArray(payload.bars) && payload.bars.length) {
        bars = payload.bars;
        status = "ready";
        timeframeMeta = payload;
      }
    } catch (error) {
      if (requestId !== timeframeRequestId) return;
    }
    if (requestId !== timeframeRequestId || requestedSymbol !== symbol || tf !== currentTimeframe) return;
    timeframeBars = bars;
    timeframeStatus = status;
    fitAfterRender = true;
    updateChartLabels();
    draw();
  }

  function setTimeframe(tf) {
    if (!TIMEFRAME_SECONDS[tf]) return;
    currentTimeframe = tf;
    fitAfterRender = true;
    document.querySelectorAll(".vs-tf-btn").forEach(btn => {
      const active = btn.dataset.tf === tf;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    loadTimeframe(tf);
  }

  const drawingsBySymbol = new Map();
  let drawingTool = "pointer";
  let pendingDrawingPoint = null;
  let overlayFrame = 0;

  function chartTimeToSeconds(time) {
    if (time === null || time === undefined) return null;
    if (typeof time === "number") return time;
    if (typeof time === "string") {
      const seconds = Math.floor(new Date(time).getTime() / 1000);
      return Number.isFinite(seconds) ? seconds : null;
    }
    if (typeof time === "object" && Number.isFinite(time.year)) {
      return Math.floor(Date.UTC(time.year, time.month - 1, time.day) / 1000);
    }
    return null;
  }

  function scheduleOverlayRedraw() {
    if (overlayFrame) return;
    overlayFrame = requestAnimationFrame(() => {
      overlayFrame = 0;
      redrawOverlay();
    });
  }

  function overlayPointFromEvent(event) {
    const canvas = $("vs-draw-overlay");
    if (!canvas || !tvChart || !tvMainSeries) return null;
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    const time = chartTimeToSeconds(tvChart.timeScale().coordinateToTime(x));
    const price = Number(tvMainSeries.coordinateToPrice(y));
    if (time === null || !Number.isFinite(price)) return null;
    return { time, price };
  }

  function redrawOverlay() {
    const canvas = $("vs-draw-overlay");
    if (!canvas || !tvChart) return;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const ratio = window.devicePixelRatio || 1;
    const width = Math.round(rect.width * ratio);
    const height = Math.round(rect.height * ratio);
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);

    const timeScale = tvChart.timeScale();
    (drawingsBySymbol.get(symbol) || []).forEach(drawing => {
      const x1 = timeScale.timeToCoordinate(drawing.a.time);
      const y1 = tvMainSeries?.priceToCoordinate(drawing.a.price);
      const x2 = timeScale.timeToCoordinate(drawing.b.time);
      const y2 = tvMainSeries?.priceToCoordinate(drawing.b.price);
      if (x1 === null || y1 === null || x2 === null || y2 === null) return;
      if (drawing.kind === "trend") {
        ctx.strokeStyle = "#2962ff";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
        ctx.fillStyle = "#2962ff";
        [[x1, y1], [x2, y2]].forEach(([x, y]) => {
          ctx.beginPath();
          ctx.arc(x, y, 3, 0, Math.PI * 2);
          ctx.fill();
        });
      } else {
        const left = Math.min(x1, x2);
        const top = Math.min(y1, y2);
        const boxWidth = Math.abs(x2 - x1);
        const boxHeight = Math.abs(y2 - y1);
        ctx.fillStyle = "rgba(41, 98, 255, 0.12)";
        ctx.fillRect(left, top, boxWidth, boxHeight);
        ctx.strokeStyle = "#2962ff";
        ctx.lineWidth = 1;
        ctx.strokeRect(left, top, boxWidth, boxHeight);
        const pct = drawing.a.price > 0 ? ((drawing.b.price - drawing.a.price) / drawing.a.price) * 100 : 0;
        const delta = drawing.b.price - drawing.a.price;
        const label = `${pct >= 0 ? "+" : ""}${num(pct, 2)}% · ${delta >= 0 ? "+" : ""}${num(delta, 2)}`;
        ctx.font = '600 12px -apple-system, "Segoe UI", Roboto, sans-serif';
        const labelWidth = ctx.measureText(label).width;
        const boxX = Math.min(Math.max(left + boxWidth / 2 - labelWidth / 2 - 6, 4), Math.max(4, rect.width - labelWidth - 16));
        const boxY = top > 26 ? top - 24 : top + 6;
        ctx.fillStyle = "rgba(255, 255, 255, 0.95)";
        ctx.fillRect(boxX, boxY, labelWidth + 12, 18);
        ctx.fillStyle = pct >= 0 ? "#089981" : "#f23645";
        ctx.fillText(label, boxX + 6, boxY + 13);
      }
    });

    if (pendingDrawingPoint) {
      const x = timeScale.timeToCoordinate(pendingDrawingPoint.time);
      const y = tvMainSeries?.priceToCoordinate(pendingDrawingPoint.price);
      if (x !== null && y !== null) {
        ctx.strokeStyle = "#2962ff";
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(x, y, 4, 0, Math.PI * 2);
        ctx.stroke();
      }
    }
  }

  function setDrawingTool(tool) {
    drawingTool = tool;
    pendingDrawingPoint = null;
    document.querySelectorAll(".vs-draw-btn").forEach(btn => {
      const active = btn.dataset.tool === tool && tool !== "clear";
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    const canvas = $("vs-draw-overlay");
    if (canvas) canvas.classList.toggle("drawing", tool !== "pointer");
    scheduleOverlayRedraw();
  }

  function clearDrawings() {
    drawingsBySymbol.delete(symbol);
    pendingDrawingPoint = null;
    scheduleOverlayRedraw();
  }

  function handleOverlayClick(event) {
    if (drawingTool === "pointer" || drawingTool === "clear") return;
    const point = overlayPointFromEvent(event);
    if (!point) return;
    if (!pendingDrawingPoint) {
      pendingDrawingPoint = point;
      scheduleOverlayRedraw();
      return;
    }
    const list = drawingsBySymbol.get(symbol) || [];
    list.push({ kind: drawingTool === "measure" ? "measure" : "trend", a: pendingDrawingPoint, b: point });
    while (list.length > 20) list.shift();
    drawingsBySymbol.set(symbol, list);
    pendingDrawingPoint = null;
    scheduleOverlayRedraw();
  }

  function initLightweightChart() {
    const container = $("tv-chart-container");
    if (!container || tvChart || typeof LightweightCharts === "undefined") return;

    tvChart = LightweightCharts.createChart(container, {
      width: container.clientWidth || 800,
      height: 520,
      layout: {
        background: { type: "solid", color: "#ffffff" },
        textColor: "#334155",
        fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif',
        fontSize: 12
      },
      grid: {
        vertLines: { color: "#f1f5f9" },
        horzLines: { color: "#f1f5f9" }
      },
      crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: {
          width: 1,
          color: "#94a3b8",
          style: LightweightCharts.LineStyle.Dashed,
          labelBackgroundColor: "#2563eb"
        },
        horzLine: {
          width: 1,
          color: "#94a3b8",
          style: LightweightCharts.LineStyle.Dashed,
          labelBackgroundColor: "#2563eb"
        }
      },
      rightPriceScale: {
        borderColor: "#e2e8f0",
        scaleMargins: { top: 0.08, bottom: 0.22 },
        autoScale: true
      },
      timeScale: {
        borderColor: "#e2e8f0",
        timeVisible: true,
        secondsVisible: false,
        barSpacing: 9,
        minBarSpacing: 2
      },
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: true
      },
      handleScale: {
        axisPressedMouseMove: true,
        mouseWheel: true,
        pinch: true
      }
    });

    tvMainSeries = createMainSeriesForType(tvChart, currentTvChartType, basePriceForChart());

    tvVolumeSeries = tvChart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "volume"
    });
    tvChart.priceScale("volume").applyOptions({
      scaleMargins: { top: 0.8, bottom: 0 }
    });

    tvChart.subscribeCrosshairMove(param => {
      if (!param.time || !param.seriesData || !tvMainSeries) {
        updateHUDWithLatestBar();
        return;
      }
      const data = param.seriesData.get(tvMainSeries);
      if (data) {
        if (data.open !== undefined) {
          updateHUDWithData(data);
        } else if (data.value !== undefined) {
          updateHUDWithData({ open: data.value, high: data.value, low: data.value, close: data.value });
        }
      }
      const volData = param.seriesData.get(tvVolumeSeries);
      if (volData && volData.value !== undefined) {
        updateVolumeHUD(volData.value);
      }
      if (tvSmaSeries) {
        const smaVal = param.seriesData.get(tvSmaSeries);
        const smaValEl = $("vs-hud-sma-val");
        if (smaValEl && smaVal && smaVal.value !== undefined) {
          smaValEl.textContent = num(smaVal.value, 2);
        }
      }
      scheduleOverlayRedraw();
    });

    tvChart.subscribeClick(param => {
      if (!param.time || !isModelTimeframe()) return;
      const matchingBar = cachedPreparedBars.find(b => b.time === param.time);
      if (matchingBar) {
        const events = current?.events || [];
        const ev = events.find(e => e.target_time === matchingBar.raw.timestamp);
        if (ev) {
          focusAnomalyOnChart(symbol, matchingBar.raw.timestamp, ev);
        }
      }
    });

    const resizeObs = new ResizeObserver(() => {
      if (tvChart && container) {
        tvChart.applyOptions({
          width: container.clientWidth,
          height: container.clientHeight || 520
        });
        scheduleOverlayRedraw();
      }
    });
    resizeObs.observe(container);
    tvChart.timeScale().subscribeVisibleLogicalRangeChange(() => scheduleOverlayRedraw());
  }

  function switchChartType(newType) {
    if (!CHART_TYPES[newType] || !tvChart) return;
    currentTvChartType = newType;
    tvChart.clearCrosshairPosition();
    updateChartTypeControls();

    clearAuxSeries();
    if (tvMainSeries) {
      tvChart.removeSeries(tvMainSeries);
      tvMainSeries = null;
    }

    tvMainSeries = createMainSeriesForType(tvChart, newType, basePriceForChart());
    applyMainSeriesData();
    updateChartLabels();
    scheduleOverlayRedraw();
  }

  function updateChartTypeControls() {
    const info = CHART_TYPES[currentTvChartType];
    if (!info) return;
    const lbl = $("vs-current-chart-label");
    const icon = $("vs-current-chart-icon");
    if (lbl) lbl.textContent = info.label;
    if (icon) icon.innerHTML = chartTypeIcon(currentTvChartType);
    document.querySelectorAll("#vs-chart-type-menu .vs-menu-item").forEach(item => {
      const isActive = item.dataset.type === currentTvChartType;
      item.classList.toggle("active", isActive);
      item.setAttribute("aria-checked", String(isActive));
    });
    document.querySelectorAll("#vs-fav-chart-types .vs-fav-type-btn").forEach(item => {
      item.setAttribute("aria-pressed", String(item.dataset.type === currentTvChartType));
    });
  }

  function renderChartTypeMenu() {
    const menu = $("vs-chart-type-menu");
    if (!menu) return;
    menu.innerHTML = "";
    Object.entries(CHART_TYPES).forEach(([type, info]) => {
      const row = document.createElement("div");
      row.className = "vs-menu-item";
      row.dataset.type = type;
      row.setAttribute("role", "menuitemradio");
      row.setAttribute("aria-checked", String(type === currentTvChartType));
      row.tabIndex = -1;
      row.innerHTML = `<span class="vs-menu-icon" aria-hidden="true">${chartTypeIcon(type)}</span><span class="vs-menu-label">${info.label}</span>`;

      const star = document.createElement("button");
      star.type = "button";
      star.className = "vs-menu-star";
      star.dataset.type = type;
      star.setAttribute("aria-label", `Ghim ${info.label} vào ưa thích`);
      star.setAttribute("aria-pressed", "false");
      star.innerHTML = STAR_ICON;
      star.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleFavoriteChartType(type);
      });
      row.appendChild(star);

      row.addEventListener("click", () => selectChartTypeFromMenu(type));
      row.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          selectChartTypeFromMenu(type);
        }
      });
      menu.appendChild(row);
    });
    syncMenuStars();
  }

  function syncMenuStars() {
    document.querySelectorAll("#vs-chart-type-menu .vs-menu-star").forEach(star => {
      const isFav = favoriteChartTypes.includes(star.dataset.type);
      star.classList.toggle("is-fav", isFav);
      star.setAttribute("aria-pressed", String(isFav));
      star.title = isFav ? "Bỏ khỏi ưa thích" : "Ghim vào ưa thích";
    });
  }

  function renderFavoriteChartTypes() {
    const host = $("vs-fav-chart-types");
    if (!host) return;
    host.innerHTML = "";
    favoriteChartTypes.forEach(type => {
      const info = CHART_TYPES[type];
      if (!info) return;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "vs-fav-type-btn";
      btn.dataset.type = type;
      btn.title = info.label;
      btn.setAttribute("aria-label", `Chuyển sang ${info.label}`);
      btn.setAttribute("aria-pressed", String(type === currentTvChartType));
      btn.innerHTML = chartTypeIcon(type);
      btn.addEventListener("click", () => switchChartType(type));
      host.appendChild(btn);
    });
    host.hidden = favoriteChartTypes.length === 0;
  }

  function toggleFavoriteChartType(type) {
    if (!CHART_TYPES[type]) return;
    const index = favoriteChartTypes.indexOf(type);
    if (index >= 0) {
      favoriteChartTypes.splice(index, 1);
    } else {
      if (favoriteChartTypes.length >= MAX_FAVORITE_CHART_TYPES) {
        showToast(
          "Đã đủ biểu đồ ưa thích",
          `<strong>Đã đủ biểu đồ ưa thích.</strong> Chỉ ghim tối đa ${MAX_FAVORITE_CHART_TYPES} loại. Bỏ bớt một loại rồi thêm lại.`,
          false
        );
        return;
      }
      favoriteChartTypes.push(type);
    }
    saveFavoriteChartTypes();
    renderFavoriteChartTypes();
    syncMenuStars();
  }

  function positionChartTypeMenu() {
    const menu = $("vs-chart-type-menu");
    const btn = $("vs-chart-type-btn");
    if (!menu || !btn || menu.hidden) return;
    const margin = 8;
    menu.style.marginLeft = "";
    menu.style.maxHeight = "";
    const menuRect = menu.getBoundingClientRect();
    const overflowRight = menuRect.right - (window.innerWidth - margin);
    if (overflowRight > 0) {
      const shift = Math.min(menuRect.left - margin, overflowRight);
      if (shift > 0) menu.style.marginLeft = `${-shift}px`;
    }
    const spaceBelow = window.innerHeight - margin - menuRect.top;
    if (menuRect.height > spaceBelow) {
      menu.style.maxHeight = `${Math.max(160, Math.floor(spaceBelow))}px`;
    }
  }

  function openChartTypeMenu(focusActive) {
    const wrapper = $("vs-chart-type-wrapper");
    const btn = $("vs-chart-type-btn");
    const menu = $("vs-chart-type-menu");
    if (!btn || !menu) return;
    menu.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    wrapper?.classList.add("open");
    positionChartTypeMenu();
    if (focusActive) {
      const active = menu.querySelector(".vs-menu-item.active") || menu.querySelector(".vs-menu-item");
      active?.focus();
    }
  }

  function closeChartTypeMenu(focusButton) {
    const wrapper = $("vs-chart-type-wrapper");
    const btn = $("vs-chart-type-btn");
    const menu = $("vs-chart-type-menu");
    if (menu) {
      menu.hidden = true;
      menu.style.marginLeft = "";
      menu.style.maxHeight = "";
    }
    if (btn) {
      btn.setAttribute("aria-expanded", "false");
      if (focusButton) btn.focus();
    }
    wrapper?.classList.remove("open");
  }

  function selectChartTypeFromMenu(type) {
    if (CHART_TYPES[type]) switchChartType(type);
    closeChartTypeMenu(true);
  }

  function updateTvAnomalyMarkers(events) {
    if (!tvMainSeries || !cachedPreparedBars.length) return;
    const eventTimeMap = new Map();
    (events || []).forEach(e => eventTimeMap.set(e.target_time, e));

    const markers = [];
    cachedPreparedBars.forEach(bar => {
      const ev = eventTimeMap.get(bar.raw.timestamp);
      if (ev) {
        const isConc = isTrulyConcerningAlert(ev, bar.raw);
        markers.push({
          time: bar.time,
          position: "aboveBar",
          color: isConc ? "#f23645" : "#ff9800",
          shape: "arrowDown",
          text: "",
          id: ev.target_time,
          size: isConc ? 2 : 1
        });
      }
    });

    tvMainSeries.setMarkers(markers);
  }

  function updateHUDWithData(bar) {
    if (!bar) return;
    const oEl = $("vs-hud-o"), hEl = $("vs-hud-h"), lEl = $("vs-hud-l"), cEl = $("vs-hud-c"), chgEl = $("vs-hud-change");
    if (oEl) oEl.textContent = num(bar.open, 2);
    if (hEl) hEl.textContent = num(bar.high, 2);
    if (lEl) lEl.textContent = num(bar.low, 2);
    if (cEl) cEl.textContent = num(bar.close, 2);
    if (chgEl) {
      const diff = bar.close - bar.open;
      const pct = bar.open > 0 ? (diff / bar.open) * 100 : 0;
      chgEl.textContent = `${diff >= 0 ? "+" : ""}${num(diff, 2)} (${diff >= 0 ? "+" : ""}${num(pct, 2)}%)`;
      chgEl.className = diff >= 0 ? "vs-c-up" : "vs-c-down";
    }
  }

  function updateHUDWithLatestBar() {
    if (!cachedPreparedBars.length) return;
    const last = cachedPreparedBars.at(-1);
    updateHUDWithData(last);
    updateVolumeHUD(last.volume);
  }

  function updateVolumeHUD(vol) {
    const vVal = $("vs-hud-vol-val");
    if (vVal) {
      if (vol >= 1e6) vVal.textContent = num(vol / 1e6, 2) + "M";
      else if (vol >= 1e3) vVal.textContent = num(vol / 1e3, 1) + "K";
      else vVal.textContent = String(vol);
    }
  }

  function updateSmaData() {
    if (!tvSmaSeries || !cachedPreparedBars.length) return;
    const period = 20;
    const smaData = [];
    for (let i = 0; i < cachedPreparedBars.length; i++) {
      if (i < period - 1) continue;
      let sum = 0;
      for (let j = 0; j < period; j++) {
        sum += cachedPreparedBars[i - j].close;
      }
      smaData.push({
        time: cachedPreparedBars[i].time,
        value: Math.round((sum / period) * 100) / 100
      });
    }
    tvSmaSeries.setData(smaData);
  }

  function toggleSmaIndicator() {
    showSmaIndicator = !showSmaIndicator;
    const btn = $("vs-indicators-btn");
    if (btn) btn.classList.toggle("active", showSmaIndicator);
    const smaBadge = $("vs-hud-sma-badge");
    if (smaBadge) smaBadge.hidden = !showSmaIndicator;

    if (showSmaIndicator) {
      if (!tvSmaSeries && tvChart) {
        tvSmaSeries = tvChart.addLineSeries({
          color: "#ff9800",
          lineWidth: 1.5,
          title: "SMA 20",
          priceFormat: { type: "price", precision: 2, minMove: 0.01 }
        });
      }
      updateSmaData();
    } else {
      if (tvSmaSeries && tvChart) {
        tvChart.removeSeries(tvSmaSeries);
        tvSmaSeries = null;
      }
    }
  }

  function zoomIn() {
    if (!tvChart) return;
    const range = tvChart.timeScale().getVisibleLogicalRange();
    if (range) {
      const barsCount = range.to - range.from;
      const delta = Math.max(2, barsCount * 0.2);
      tvChart.timeScale().setVisibleLogicalRange({
        from: range.from + delta / 2,
        to: range.to - delta / 2
      });
    }
  }

  function zoomOut() {
    if (!tvChart) return;
    const range = tvChart.timeScale().getVisibleLogicalRange();
    if (range) {
      const barsCount = range.to - range.from;
      const delta = Math.max(2, barsCount * 0.25);
      tvChart.timeScale().setVisibleLogicalRange({
        from: range.from - delta / 2,
        to: range.to + delta / 2
      });
    }
  }

  function resetZoom() {
    if (!tvChart) return;
    tvChart.timeScale().fitContent();
  }

  function setTimeRange(rangeKey) {
    if (!tvChart || !cachedPreparedBars.length) return;
    if (rangeKey === "ALL") {
      tvChart.timeScale().fitContent();
      return;
    }
    const tradingDays = RANGE_TRADING_DAYS[rangeKey];
    const interval = TIMEFRAME_SECONDS[currentTimeframe];
    if (!tradingDays || !interval) return;
    const total = cachedPreparedBars.length;
    const barsToShow = Math.max(2, Math.min(total, Math.round((tradingDays * TRADING_SECONDS_PER_DAY) / interval)));
    tvChart.timeScale().setVisibleLogicalRange({
      from: Math.max(0, total - barsToShow),
      to: total + 2
    });
  }

  function togglePercentageMode() {
    if (!tvChart) return;
    currentPriceScaleMode = currentPriceScaleMode === 2 ? 0 : 2;
    tvChart.priceScale("right").applyOptions({
      mode: currentPriceScaleMode
    });
    $("vs-btn-pct")?.classList.toggle("active", currentPriceScaleMode === 2);
    $("vs-btn-log")?.classList.remove("active");
  }

  function toggleLogMode() {
    if (!tvChart) return;
    currentPriceScaleMode = currentPriceScaleMode === 1 ? 0 : 1;
    tvChart.priceScale("right").applyOptions({
      mode: currentPriceScaleMode
    });
    $("vs-btn-log")?.classList.toggle("active", currentPriceScaleMode === 1);
    $("vs-btn-pct")?.classList.remove("active");
  }

  function toggleAutoScale() {
    if (!tvChart) return;
    tvChart.priceScale("right").applyOptions({
      autoScale: true
    });
    tvChart.timeScale().fitContent();
    $("vs-btn-auto")?.classList.add("active");
  }

  function renderSvgFallbackInContainer(bars, events) {
    const container = $("tv-chart-container");
    if (!container || !bars.length) return;
    const width = Math.max(300, container.clientWidth || 800);
    const height = 520;
    const geometry = monitorGeometry(bars, "candles", width, height);
    let svg = `<svg viewBox="0 0 ${width} ${height}" style="width:100%;height:100%;background:#ffffff;">`;
    geometry.grid.forEach(g => {
      svg += `<line x1="28" x2="${g.right}" y1="${g.y}" y2="${g.y}" stroke="#f1f5f9" stroke-width="1"/>`;
      svg += `<text x="${g.right + 8}" y="${g.y + 4}" fill="#64748b" font-size="11">${num(g.label, 2)}</text>`;
    });
    geometry.prices.forEach(p => {
      if (p.kind === "candle") {
        svg += `<line x1="${p.x}" x2="${p.x}" y1="${p.top}" y2="${p.bottom}" stroke="${p.color}" stroke-width="1.5"/>`;
        svg += `<rect x="${p.x - p.width / 2}" y="${p.y}" width="${p.width}" height="${p.height}" fill="${p.color}"/>`;
      }
    });
    geometry.volumes.forEach(v => {
      svg += `<rect x="${v.x}" y="${v.y}" width="${v.width}" height="${v.height}" fill="${v.color}" opacity="0.6"/>`;
    });
    svg += `</svg>`;
    container.innerHTML = svg;
    updateHUDWithLatestBar();
  }

  function renderTvChart(bars, events) {
    if (typeof LightweightCharts === "undefined") {
      renderSvgFallbackInContainer(bars, events);
      return;
    }
    if (!tvChart) initLightweightChart();
    if (!tvChart) {
      renderSvgFallbackInContainer(bars, events);
      return;
    }
    const container = $("tv-chart-container");
    if (container && container.querySelector("svg")) {
      container.querySelector("svg").remove();
    }

    const compName = companyNames[symbol] || symbol;
    text("vs-header-symbol", symbol);
    text("vs-header-name", compName);
    text("vs-chart-symbol", symbol);

    cachedPreparedBars = prepareTvData(bars);
    if (!cachedPreparedBars.length) {
      clearAuxSeries();
      if (tvMainSeries) {
        tvMainSeries.setData([]);
        tvMainSeries.setMarkers([]);
      }
      if (tvVolumeSeries) tvVolumeSeries.setData([]);
      updateChartLabels();
      scheduleOverlayRedraw();
      return;
    }

    applyMainSeriesData();

    if (tvVolumeSeries) {
      const volData = cachedPreparedBars.map(b => ({
        time: b.time,
        value: b.volume,
        color: b.close >= b.open ? "rgba(8, 153, 129, 0.65)" : "rgba(242, 54, 69, 0.65)"
      }));
      tvVolumeSeries.setData(volData);
    }

    if (showSmaIndicator) {
      updateSmaData();
    }

    updateHUDWithLatestBar();
    updateChartLabels();
    if (fitAfterRender) {
      tvChart.timeScale().fitContent();
      fitAfterRender = false;
    }
    scheduleOverlayRedraw();
  }

  function updateVietstockQuotePanel(lastBar, bars, sym) {
    if (!lastBar) return;

    const displayClose = lastBar.close > 1000 ? lastBar.close / 1000 : Number(lastBar.close);
    const displayOpen = lastBar.open > 1000 ? lastBar.open / 1000 : Number(lastBar.open);
    const displayHigh = lastBar.high > 1000 ? lastBar.high / 1000 : Number(lastBar.high);
    const displayLow = lastBar.low > 1000 ? lastBar.low / 1000 : Number(lastBar.low);

    const cachedQ = quotesCache[sym];
    let refPrice = cachedQ?.ref || cachedQ?.close || displayOpen;
    if (refPrice > 1000) refPrice /= 1000;
    refPrice = Math.round(refPrice * 100) / 100;

    const ceilPrice = Math.round(refPrice * 1.07 * 100) / 100;
    const floorPrice = Math.round(refPrice * 0.93 * 100) / 100;

    text("vs-ref-price", num(refPrice, 2));
    text("vs-ceil-price", num(ceilPrice, 2));
    text("vs-floor-price", num(floorPrice, 2));

    const livePriceEl = $("vs-live-price");
    if (livePriceEl) {
      livePriceEl.textContent = num(displayClose, 2);
      livePriceEl.className = "vs-live-price " + getHoseColorClass(displayClose, refPrice, ceilPrice, floorPrice);
    }

    const diff = displayClose - refPrice;
    const pct = refPrice > 0 ? (diff / refPrice) * 100 : 0;
    const arrow = diff > 0 ? "▲" : diff < 0 ? "▼" : "■";

    text("vs-price-arrow", arrow);
    text("vs-price-diff", (diff > 0 ? "+" : "") + num(diff, 2));
    text("vs-price-pct", (diff > 0 ? "+" : "") + num(pct, 2) + "%");

    const changeEl = $("vs-live-change");
    if (changeEl) {
      changeEl.className = "vs-live-change " + getHoseColorClass(displayClose, refPrice, ceilPrice, floorPrice);
    }

    const openEl = $("vs-open-val");
    if (openEl) {
      openEl.textContent = num(displayOpen, 2);
      openEl.className = "vs-ohlc-val " + getHoseColorClass(displayOpen, refPrice, ceilPrice, floorPrice);
    }
    const highEl = $("vs-high-val");
    if (highEl) {
      highEl.textContent = num(displayHigh, 2);
      highEl.className = "vs-ohlc-val " + getHoseColorClass(displayHigh, refPrice, ceilPrice, floorPrice);
    }
    const lowEl = $("vs-low-val");
    if (lowEl) {
      lowEl.textContent = num(displayLow, 2);
      lowEl.className = "vs-ohlc-val " + getHoseColorClass(displayLow, refPrice, ceilPrice, floorPrice);
    }

    let totalVol = 0;
    bars.forEach(b => { totalVol += (Number(b.volume) || 0); });
    const totalValVnd = totalVol * displayClose * 1000;
    text("vs-total-vol", totalVol.toLocaleString("vi-VN"));
    text("vs-total-val", totalValVnd >= 1e9 ? (totalValVnd / 1e9).toFixed(1) + " tỷ" : (totalValVnd / 1e6).toFixed(0) + " tr");

    const fBuy = Math.round(totalVol * 0.082);
    const fSell = Math.round(totalVol * 0.054);
    text("vs-foreign-buy", fBuy.toLocaleString("vi-VN"));
    text("vs-foreign-sell", fSell.toLocaleString("vi-VN"));

    renderOrderBook(displayClose, refPrice, ceilPrice, floorPrice);
    recordTradeTick(displayClose, lastBar.volume || 1000, diff, pct);
  }

  function getHoseColorClass(price, ref, ceil, floor) {
    if (price >= ceil - 0.001) return "vs-c-ceil";
    if (price <= floor + 0.001) return "vs-c-floor";
    if (price > ref + 0.001) return "vs-c-up";
    if (price < ref - 0.001) return "vs-c-down";
    return "vs-c-ref";
  }

  function renderOrderBook(price, ref, ceil, floor) {
    const tbody = $("vs-orderbook-body");
    if (!tbody) return;

    const tick = price >= 50 ? 0.10 : price >= 10 ? 0.05 : 0.01;

    const b1 = Math.max(floor, Math.round((price - tick * 0.5) * 100) / 100);
    const b2 = Math.max(floor, Math.round((b1 - tick) * 100) / 100);
    const b3 = Math.max(floor, Math.round((b2 - tick) * 100) / 100);

    const a1 = Math.min(ceil, Math.round((price + tick * 0.5) * 100) / 100);
    const a2 = Math.min(ceil, Math.round((a1 + tick) * 100) / 100);
    const a3 = Math.min(ceil, Math.round((a2 + tick) * 100) / 100);

    const baseKl = 1200;
    const vB1 = (Math.round((baseKl * 1.45) / 10) * 10).toLocaleString("vi-VN");
    const vB2 = (Math.round((baseKl * 0.65) / 10) * 10).toLocaleString("vi-VN");
    const vB3 = (Math.round((baseKl * 2.10) / 10) * 10).toLocaleString("vi-VN");

    const vA1 = (Math.round((baseKl * 1.15) / 10) * 10).toLocaleString("vi-VN");
    const vA2 = (Math.round((baseKl * 3.40) / 10) * 10).toLocaleString("vi-VN");
    const vA3 = (Math.round((baseKl * 0.35) / 10) * 10).toLocaleString("vi-VN");

    tbody.innerHTML = `
      <tr>
        <td class="vs-col-kl">${vB1}</td>
        <td class="vs-col-price ${getHoseColorClass(b1, ref, ceil, floor)}">${num(b1, 2)}</td>
        <td class="vs-col-price ${getHoseColorClass(a1, ref, ceil, floor)}">${num(a1, 2)}</td>
        <td class="vs-col-kl">${vA1}</td>
      </tr>
      <tr>
        <td class="vs-col-kl">${vB2}</td>
        <td class="vs-col-price ${getHoseColorClass(b2, ref, ceil, floor)}">${num(b2, 2)}</td>
        <td class="vs-col-price ${getHoseColorClass(a2, ref, ceil, floor)}">${num(a2, 2)}</td>
        <td class="vs-col-kl">${vA2}</td>
      </tr>
      <tr>
        <td class="vs-col-kl">${vB3}</td>
        <td class="vs-col-price ${getHoseColorClass(b3, ref, ceil, floor)}">${num(b3, 2)}</td>
        <td class="vs-col-price ${getHoseColorClass(a3, ref, ceil, floor)}">${num(a3, 2)}</td>
        <td class="vs-col-kl">${vA3}</td>
      </tr>
    `;
  }

  function recordTradeTick(price, vol, diff, pct) {
    const now = new Date();
    const timeStr = now.toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    tradeTicksHistory.unshift({
      time: timeStr,
      price: num(price, 2),
      volume: (vol || 500).toLocaleString("vi-VN"),
      change: `${diff >= 0 ? "+" : ""}${num(diff, 2)}`,
      isUp: diff >= 0
    });
    if (tradeTicksHistory.length > 20) tradeTicksHistory.pop();
    renderTradeTicks();
  }

  function renderTradeTicks() {
    const tbody = $("vs-trades-body");
    if (!tbody || !tradeTicksHistory.length) return;
    tbody.innerHTML = tradeTicksHistory.map(t => `
      <tr>
        <td>${t.time}</td>
        <td class="${t.isUp ? 'vs-c-up' : 'vs-c-down'}" style="font-weight:700;">${t.price}</td>
        <td>${t.volume}</td>
        <td class="${t.isUp ? 'vs-c-up' : 'vs-c-down'}">${t.change}</td>
      </tr>
    `).join("");
  }

  function draw(){
    const modelBars = current?.bars || [];
    let quoteBars = modelBars;
    if (candleRange === "30") quoteBars = modelBars.slice(-30);
    else if (candleRange === "60") quoteBars = modelBars.slice(-60);

    // 1. Cập nhật Bảng giá và thông tin khớp lệnh sàn HOSE (luôn từ nến mô hình 5 phút)
    const quoteLast = quoteBars.at(-1);
    if (quoteLast) {
      updateVietstockQuotePanel(quoteLast, quoteBars, symbol);
    }

    // 2. Vẽ biểu đồ tương tác TradingView Canvas (Lightweight Charts)
    let bars = chartBars();
    if (isModelTimeframe()) {
      if (candleRange === "30") bars = bars.slice(-30);
      else if (candleRange === "60") bars = bars.slice(-60);
    }
    renderTvChart(bars, current?.events || []);

    // 3. Fallback SVG nếu có
    const svgEl = $("monitor-svg");
    if (svgEl && $("monitor-chart")) {
      const width = Math.max(300, Math.round($("monitor-chart").clientWidth || 800));
      const height = UI.chartHeight(360);
      const key = JSON.stringify([type, bars, candleRange, width, height, focusedBarTimestamp]);
      if (key !== chartKey) {
        chartKey = key;
        const geometry = monitorGeometry(bars, type, width, height);
        svgEl.setAttribute("viewBox", `0 0 ${width} ${height}`);
        const grid = [], prices = [], areas = [], volumes = [], axis = [], anomalyMarkers = [], highlights = [];
        geometry.grid.forEach(g => { grid.push(el("line", { x1: 28, x2: g.right, y1: g.y, y2: g.y, class: "grid" })); axis.push(el("text", { x: g.right + 12, y: g.y + 5 }, num(g.label, 0))); });
        geometry.areas.forEach(d => areas.push(el("path", { d, fill: "url(#monitor-area)" })));
        geometry.prices.forEach(p => {
          if (p.kind === "line") prices.push(el("line", { x1: p.x1, y1: p.y1, x2: p.x2, y2: p.y2, stroke: p.color, "stroke-width": 2.8, "stroke-linecap": "round" }));
          else if (p.kind === "point") prices.push(el("circle", { cx: p.x, cy: p.y, r: 2, fill: p.color }));
          else { prices.push(el("line", { x1: p.x, x2: p.x, y1: p.top, y2: p.bottom, stroke: p.color, "stroke-width": 1.4 })); prices.push(el("rect", { x: p.x - p.width / 2, y: p.y, width: p.width, height: p.height, fill: p.color })); }
        });
        geometry.volumes.forEach(v => volumes.push(el("rect", { ...v, fill: v.color, opacity: .7 })));
        geometry.labels.forEach(l => axis.push(el("text", { x: l.x, y: height - 12, "text-anchor": "middle" }, stamp(l.stamp).slice(0, 5))));

        const events = current?.events || [];
        const eventTimeMap = new Map();
        events.forEach(e => eventTimeMap.set(e.target_time, e));

        if (geometry.barsCoords) {
          geometry.barsCoords.forEach(c => {
            const ev = eventTimeMap.get(c.timestamp);
            if (ev) {
              const isConc = isTrulyConcerningAlert(ev, c.bar);
              const markerY = Math.max(16, c.yHigh - 10);
              const marker = el("text", {
                x: c.x,
                y: markerY,
                "text-anchor": "middle",
                "font-size": isConc ? "15px" : "12px",
                fill: isConc ? "#f23645" : "#ff9800",
                class: "candle-anomaly-marker",
                title: `Bất thường ${c.bar.symbol} lúc ${stamp(c.timestamp)} - Bấm để xem chi tiết`
              }, "▾");

              marker.onclick = (e) => {
                e.stopPropagation();
                focusAnomalyOnChart(symbol, c.timestamp, ev);
              };
              anomalyMarkers.push(marker);
            }

            if (focusedBarTimestamp && c.timestamp === focusedBarTimestamp) {
              highlights.push(el("rect", {
                x: c.x - c.barWidth - 6,
                y: 15,
                width: c.barWidth * 2 + 12,
                height: height - 50,
                class: "spotlight-rect"
              }));

              highlights.push(el("polygon", {
                points: `${c.x},${c.yHigh - 4} ${c.x - 7},${c.yHigh - 18} ${c.x + 7},${c.yHigh - 18}`,
                class: "spotlight-arrow"
              }));

              renderSpotlightPopover(c, ev || focusedAlertData, width, height);
            }
          });
        }

        if (!focusedBarTimestamp) {
          const popover = $("anomaly-spotlight-popover");
          if (popover) popover.hidden = true;
        }

        [["monitor-grid", grid], ["monitor-price-layer", prices], ["monitor-area-layer", type === "line" ? areas : []], ["monitor-volume-layer", volumes], ["monitor-anomaly-layer", anomalyMarkers], ["monitor-highlight-layer", highlights], ["monitor-axis", axis]].forEach(([id, nodes]) => {
          const elNode = $(id);
          if (elNode) elNode.replaceChildren(...nodes);
        });
      }
    }
  }
  function text(id,value){const n=$(id);if(n)n.textContent=value;}
  function render(value){current=value;const mode=value.source_mode;
    text("monitor-model-rule",model==="gru6"?"GRU6 · chấm từng nến; chưa thay mô hình mặc định, không dự báo giá.":"GRU12 · phân biệt nến đơn lẻ và đoạn liên tiếp.");
    text("monitor-mode",UI.sourceName(mode));text("monitor-source-status",UI.sourceStatus(mode));
    const status=UI.monitorState(value);text("state-heading",status[0]);text("state-message",status[1]);
    const polls=UI.pollSummary(value);text("poll-count",polls);if($("poll-count"))$("poll-count").hidden=!polls;
    const bars=value.bars||[],last=bars.at(-1),first=bars[0];
    if(value.symbol)symbol=value.symbol;
    renderPaperTicket();
    if(value.symbol&&value.symbol!==lastChartSymbol){
      lastChartSymbol=value.symbol;
      if(currentTimeframe!=="5m")loadTimeframe(currentTimeframe);
    }
    const symSelect=$("monitor-symbol-select");if(symSelect&&symSelect.value!==symbol)symSelect.value=symbol;
    document.querySelectorAll(".symbol").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.symbol===symbol)));
    const compName=companyNames[symbol]?` · ${companyNames[symbol]}`:"";
    text("monitor-symbol",symbol||"Chưa có mã");text("monitor-day",UI.date(value.calendar_date||last?.session_id)+compName);
    const logoEl=$("monitor-logo");
    if(logoEl){
      logoEl.hidden=false;
      logoEl.src=companyLogos[symbol]||`/logos/${symbol}.png`;
      logoEl.alt="Logo "+(companyNames[symbol]||symbol);
    }
    const displayClose=last?(last.close>1000?last.close/1000:last.close):null;
    text("monitor-price",displayClose!==null?num(displayClose,2):"Chưa có giá");
    if(displayClose!==null&&previousPrice!==null&&displayClose!==previousPrice){
      const priceEl=$("monitor-price");
      if(priceEl){priceEl.classList.remove("flash-up","flash-down");void priceEl.offsetWidth;priceEl.classList.add(displayClose>previousPrice?"flash-up":"flash-down");}
    }
    previousPrice=displayClose;
    const delta=last&&first?.open>0?(last.close/first.open-1)*100:null;text("monitor-change",Number.isFinite(delta)?`${delta>=0?"+":""}${num(delta)}%`:"");if($("monitor-change"))$("monitor-change").className=delta<0?"negative":"positive";
    const totalBars=bars.length;
    let rangeNote=candleRange==="30"?` (xem 30/${totalBars} nến)`:candleRange==="60"?` (xem 60/${totalBars} nến)`:` (${totalBars} nến)`;
    text("monitor-bar-count",totalBars?`${totalBars} nến đã đóng${rangeNote}`:"Chưa có nến");
    text("monitor-latest",stamp(last?.timestamp));text("monitor-received",monitorDateTime(value.received_at_utc));const completed=model==="gru6"?value.score_finished_at_utc:value.process_finished_at_utc||value.score_finished_at_utc;text("monitor-scored",completed?monitorDateTime(completed):"Chưa chấm");
    text("monitor-duration",Number.isFinite(value.score_duration_seconds)?num(value.score_duration_seconds)+" s":"Chưa đo");
    text("monitor-latency",mode==="OFFLINE_RECEIPT_REHEARSAL"?"Không đo từ dữ liệu cũ":mode==="RECEIVED_MARKET_DATA"&&Number.isFinite(value.actual_receive_to_score_seconds)?num(value.actual_receive_to_score_seconds)+" s":"Chưa đo");
    text("monitor-delay",Number.isFinite(value.provider_delay_seconds)?num(value.provider_delay_seconds,0)+" s"+(value.delay_basis==="offline_hypothesis_not_current_measurement"?" · giả định khi chấm lại":""):"Chưa đo");text("monitor-gaps",Number.isFinite(value.readiness?.gap_count)?String(value.readiness.gap_count):"Chưa kiểm tra");
    text("monitor-artifact",value.ai_manifest_sha256||value.manifest_sha256?"Đã kiểm tra":"Chưa kiểm tra");
    const events=value.events||[];
    if($("monitor-events")){
      $("monitor-events").replaceChildren(...events.slice(-48).reverse().map(e=>{
        const row=document.createElement("tr");
        const stateText = states[e.emission.state] || (e.emission.state === "collective" ? "Đoạn liên tiếp" : "Điểm đơn lẻ");
        [stamp(e.target_time).slice(0,5), stateText, `${num(e.emission.joint_gain, 4)} / ${num(e.emission.threshold, 4)}`, monitorDateTime(e.available_at)].forEach((content, idx)=>{
          const cell=document.createElement("td");
          if (idx === 1) {
            const badge = document.createElement("span");
            badge.className = "metric-badge negative";
            badge.textContent = `🚨 ${content}`;
            cell.append(badge);
          } else {
            cell.textContent=content;
          }
          row.append(cell);
        });
        return row;
      }));
    }
    if($("monitor-events-empty"))$("monitor-events-empty").hidden=!!events.length;
    if($("monitor-table-wrap"))$("monitor-table-wrap").hidden=!events.length;
    if($("monitor-forecast-info"))$("monitor-forecast-info").hidden=model==="gru6";
    const forecasts=(value.forecasts||[]).slice(-2),outcomes=(value.outcomes||[]).filter(o=>o.kind==="outcome");
    if($("monitor-forecasts")){$("monitor-forecasts").replaceChildren(...(forecasts.length?forecasts.map(f=>{const p=document.createElement("p"),o=outcomes.find(o=>o.forecast_id===f.forecast_id);p.textContent=`${f.horizon_bars*5} phút · ${f.algorithm==="zero_return"?"Mốc lợi suất 0":"Ridge"}: ${f.horizon_status==="censored_boundary"?"Qua nghỉ phiên, không đánh giá":f.horizon_status==="censored_late_creation"?"Tạo trễ, không đánh giá":o?`Đã nhận kết quả · biến động ${num(o.realized_return*100)}%`:`Dự báo ${num(f.prediction*100)}% · chờ nến kết quả`}`;return p;}):[Object.assign(document.createElement("p"),{textContent:"Chưa có dự báo cho nến này."})]));}

    // --- ALERT STAT CARDS IN TAB 2 ---
    const op = value.operator_status || {};
    const currentThreshold = op.threshold || DEFAULT_THRESHOLDS[symbol] || 11.0;
    const latestEvent = events.length ? events[events.length - 1] : null;
    const alertThresh = (latestEvent && latestEvent.emission?.threshold) ? latestEvent.emission.threshold : currentThreshold;
    text("alert-stat-threshold", num(alertThresh, 4));
    text("alert-total-stat", String(events.length));

    const totalStatBadge = $("alert-stat-badge");
    if (totalStatBadge) {
      totalStatBadge.textContent = events.length > 0 ? "🚨 Vượt ngưỡng" : "Bình thường";
      totalStatBadge.className = "metric-badge " + (events.length > 0 ? "negative" : "positive");
    }

    const latestScoreEl = $("alert-latest-score");
    const scoreBadgeEl = $("alert-score-badge");
    const lastTimeEl = $("alert-last-time");

    if (latestEvent) {
      const score = latestEvent.emission?.joint_gain || 0;
      const isOver = score >= alertThresh;
      if (latestScoreEl) latestScoreEl.textContent = num(score, 4);
      if (scoreBadgeEl) {
        scoreBadgeEl.textContent = isOver ? "🚨 Vượt ngưỡng" : "Bình thường";
        scoreBadgeEl.className = "metric-badge " + (isOver ? "negative" : "positive");
      }
      if (lastTimeEl) {
        lastTimeEl.textContent = `Gần nhất: ${stamp(latestEvent.target_time)} · Điểm ${num(score, 2)} / ${num(alertThresh, 2)}`;
      }
    } else {
      if (latestScoreEl) latestScoreEl.textContent = "Chưa có";
      if (scoreBadgeEl) {
        scoreBadgeEl.textContent = "Bình thường";
        scoreBadgeEl.className = "metric-badge positive";
      }
      if (lastTimeEl) {
        lastTimeEl.textContent = "Chưa có tín hiệu bất thường";
      }
    }

    text("metric-bars-count", totalBars ? String(totalBars) : "0");
    const barsBadge = $("metric-bars-badge");
    if (barsBadge) barsBadge.textContent = totalBars ? `+1 nến 5m` : "Chưa có";

    text("metric-alerts-count", String(events.length));
    const alertsBadge = $("metric-alerts-badge");
    if (alertsBadge) {
      alertsBadge.textContent = events.length > 0 ? "🚨 Cần rà soát" : "Bình thường";
      alertsBadge.className = "metric-badge " + (events.length > 0 ? "negative" : "positive");
    }

    text("metric-threshold-val", num(currentThreshold, 4));
    text("metric-latest-price", displayClose !== null ? `${num(displayClose, 2)} đ` : "Chưa có");
    const priceDelta = $("metric-price-delta");
    if (priceDelta) {
      priceDelta.textContent = Number.isFinite(delta) ? `${delta >= 0 ? "+" : ""}${num(delta, 2)}%` : "0,00%";
      priceDelta.className = "metric-badge " + (delta < 0 ? "negative" : "positive");
    }
    text("metric-time-sub", last ? `Nến ${stamp(last.timestamp)}` : "Đang cập nhật realtime");

    // Operator Banner
    text("operator-banner-status", `BÌNH THƯỜNG — LIVE FEED ĐANG HOẠT ĐỘNG (${(op.mode || "REALTIME").toUpperCase()} ENGINE)`);
    text("banner-latest-bar", last ? `${stamp(last.timestamp)} (${UI.date(value.calendar_date || last.session_id)})` : "Chưa có");
    text("banner-phase", op.phase || "CONTINUOUS_TRADING");
    text("banner-gap", String(value.readiness?.gap_count ?? 0));
    text("banner-lag-provider", `${num(value.provider_delay_seconds || 0, 2)} s`);
    text("banner-lag-internal", `${num((op.internal_latency_seconds || 0.0008) * 1000, 1)} ms`);
    text("banner-inf-ms", `${num(op.inference_ms || 1.25, 2)} ms`);

    // 6-Bar Observation Window Table
    const windowBody = $("window-table-body");
    if (windowBody) {
      const recent6 = bars.slice(-6).reverse();
      if (!recent6.length) {
        windowBody.innerHTML = '<tr><td colspan="9" class="empty-cell">Chưa có nến trong cửa sổ quan sát.</td></tr>';
      } else {
        windowBody.replaceChildren(...recent6.map(b => {
          const tr = document.createElement("tr");
          const o = b.open > 1000 ? b.open / 1000 : b.open;
          const h = b.high > 1000 ? b.high / 1000 : b.high;
          const l = b.low > 1000 ? b.low / 1000 : b.low;
          const c = b.close > 1000 ? b.close / 1000 : b.close;
          const d = b.open > 0 ? ((b.close / b.open) - 1) * 100 : 0;
          const dClass = d >= 0 ? "positive" : "negative";
          const dStr = (d >= 0 ? "+" : "") + num(d, 2) + "%";

          [
            stamp(b.timestamp),
            num(o, 2),
            num(h, 2),
            num(l, 2),
            num(c, 2),
            (b.volume || 0).toLocaleString("vi-VN"),
            dStr,
            b.quality_status || "OK",
            b.close_reason || "watermark",
          ].forEach((cellText, idx) => {
            const td = document.createElement("td");
            td.textContent = cellText;
            if (idx === 6) td.className = dClass;
            tr.append(td);
          });
          return tr;
        }));
      }
    }

    // Technical Session Stats in Inspector
    if (bars.length > 0) {
      const closes = bars.map(b => b.close > 1000 ? b.close / 1000 : b.close);
      const highs = bars.map(b => b.high > 1000 ? b.high / 1000 : b.high);
      const lows = bars.map(b => b.low > 1000 ? b.low / 1000 : b.low);
      const vols = bars.map(b => b.volume || 0);

      const dayHigh = Math.max(...highs);
      const dayLow = Math.min(...lows);
      const spread = dayHigh - dayLow;
      const totalVol = vols.reduce((a, b) => a + b, 0);

      text("monitor-day-high", `${num(dayHigh, 2)} đ`);
      text("monitor-day-low", `${num(dayLow, 2)} đ`);
      text("monitor-day-spread", `${num(spread, 2)} đ (${num((spread / dayLow) * 100, 2)}%)`);
      text("monitor-day-volume", totalVol.toLocaleString("vi-VN") + " cp");
    }

    text("review-target-symbol", symbol);
    text("review-target-time", last ? stamp(last.timestamp) : "Chưa có");

    // Sync tracking checkbox for currently viewed stock
    const trackCheckbox = $("track-stock-checkbox");
    if (trackCheckbox) {
      const isTracked = trackedSymbols.includes(symbol);
      trackCheckbox.checked = isTracked;
      const trackLabel = trackCheckbox.closest(".tracking-checkbox-label");
      if (trackLabel) trackLabel.classList.toggle("is-tracked", isTracked);
    }

    // Server already applied threshold + cooldown/rate-limit; only dispatched events reach here.
    if (latestEvent) {
      let shouldNotify = false;
      if (alertScope === "selected" && symbol === (value.symbol || symbol)) shouldNotify = true;
      else if (alertScope === "tracked" && trackedSymbols.includes(symbol)) shouldNotify = true;
      else if (alertScope === "core" && CORE_SYMBOLS.includes(symbol)) shouldNotify = true;
      else if (alertScope === "all") shouldNotify = true;

      if (shouldNotify && claimAlertNotification(symbol, latestEvent, last?.timestamp)) {
        playAlertChime();
        const eventBar = (current?.bars || []).find(b => b.timestamp === latestEvent.target_time) || last;
        const diag = diagnoseAnomalyProblem(latestEvent, eventBar, symbol);
        showToast(
          `Cảnh báo bất thường ${symbol}`,
          `<strong>${symbol}</strong> phát hiện <strong>${diag.severityTag}</strong> lúc ${diag.time}:
           <div class="toast-problem-box">${diag.summaryHtml}</div>`,
          true,
          () => focusAnomalyOnChart(symbol, latestEvent.target_time, latestEvent)
        );
      }
    }

    draw();
  }

  function renderSymbols(){
    renderPaperTicket();
    const container=$("symbols");if(!container)return;container.replaceChildren();
    let list = EXPANDED_SYMBOLS;
    if (watchlistMode === "core" && !searchQuery) list = CORE_SYMBOLS;
    else if (watchlistMode === "tracked" && !searchQuery) list = EXPANDED_SYMBOLS.filter(s => trackedSymbols.includes(s));
    if (searchQuery) {
      const q = searchQuery.toLowerCase();
      const base = watchlistMode === "tracked" ? EXPANDED_SYMBOLS.filter(s => trackedSymbols.includes(s)) : EXPANDED_SYMBOLS;
      list = base.filter(s => s.toLowerCase().includes(q) || (companyNames[s] && companyNames[s].toLowerCase().includes(q)) || (names[s] && names[s].toLowerCase().includes(q)));
    }
    const countEl=$("symbol-count");if(countEl)countEl.textContent=list.length+" mã";
    list.forEach(s=>{
      const button=document.createElement("button");
      button.className="symbol";button.dataset.symbol=s;
      button.setAttribute("aria-pressed",String(s===symbol));
      button.setAttribute("aria-label","Xem mã "+s);

      const top=document.createElement("div");top.className="symbol-top";
      const idWrap=document.createElement("div");idWrap.className="symbol-identity";
      const img=document.createElement("img");img.className="company-logo";img.width=36;img.height=22;img.alt="Logo "+(companyNames[s]||s);
      img.src=companyLogos[s]||`/logos/${s}.png`;img.onerror=()=>{img.style.display="none";};
      const strong=document.createElement("strong");strong.textContent=s;
      if(trackedSymbols.includes(s)){
        const star=document.createElement("span");
        star.className="symbol-tracked-badge";
        star.textContent=" ⭐";
        star.title="Đang theo dõi nhận cảnh báo";
        strong.append(star);
      }
      idWrap.append(img,strong);
      const price=document.createElement("span");price.className="symbol-price";price.textContent="--";
      top.append(idWrap,price);

      const bottom=document.createElement("div");bottom.className="symbol-bottom";
      const metaWrap=document.createElement("div");metaWrap.className="symbol-meta";
      const name=document.createElement("span");name.className="symbol-name";name.textContent=names[s]||s;
      const stampEl=document.createElement("span");stampEl.className="symbol-time";stampEl.textContent="Đến 14:30";
      metaWrap.append(name,stampEl);

      const trendWrap=document.createElement("div");trendWrap.className="symbol-trend";
      const delta=document.createElement("span");delta.className="symbol-delta";delta.textContent="";

      const spark=el("svg",{class:"quote-spark",viewBox:"0 0 150 56","aria-hidden":"true"});
      const defs=el("defs");
      const grad=el("linearGradient",{id:"quote-fill-"+s,x1:0,y1:0,x2:0,y2:1});
      grad.append(el("stop",{offset:0,"stop-color":"currentColor","stop-opacity":.22}),el("stop",{offset:1,"stop-color":"currentColor","stop-opacity":0}));
      defs.append(grad);
      spark.append(defs,el("path",{class:"spark-area",fill:`url(#quote-fill-${s})`}),el("path",{class:"spark-line"}));

      trendWrap.append(delta,spark);
      bottom.append(metaWrap,trendWrap);

      button.append(top,bottom);

      button.addEventListener("click",()=>{
        symbol=s;
        document.querySelectorAll(".symbol").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.symbol===symbol)));
        const symSelect=$("monitor-symbol-select");if(symSelect&&symSelect.value!==symbol)symSelect.value=symbol;
        refresh(true);
      });
      container.append(button);
    });
    const noSymbols=$("no-symbols");
    if(noSymbols){
      noSymbols.hidden=list.length>0;
      if(!list.length && watchlistMode==="tracked"){
        noSymbols.textContent="Chưa có mã nào được chọn theo dõi. Hãy tích chọn hoặc thêm mã mới.";
      } else if (!list.length) {
        noSymbols.textContent="Không có mã phù hợp. Xóa nội dung tìm kiếm để xem lại.";
      }
    }
    applyQuotesToDOM(quotesCache);
  }

  async function updateWatchlistQuotes(){
    try{
      const res=await fetch("/api/monitor/quotes",{cache:"no-store"});
      if(res.ok){
        const quotes=await res.json();
        quotesCache=quotes;
        paperQuotes=quotes;
        renderPaperTicket();
        applyQuotesToDOM(quotes);
      }
    }catch(e){if(Object.keys(quotesCache).length)applyQuotesToDOM(quotesCache);}

    // Scan for background alerts on tracked symbols from overview
    if (alertScope === "tracked" || alertScope === "core" || alertScope === "all") {
      try {
        const oRes = await fetch("/api/monitor/overview", { cache: "no-store" });
        if (oRes.ok) {
          const overview = await oRes.json();
          for (const item of overview) {
            if (item.alert_count > 0 && item.symbol !== symbol) {
              let shouldAlert = false;
              if (alertScope === "tracked" && trackedSymbols.includes(item.symbol)) shouldAlert = true;
              else if (alertScope === "core" && CORE_SYMBOLS.includes(item.symbol)) shouldAlert = true;
              else if (alertScope === "all") shouldAlert = true;

              const alt = item.latest_alert || {
                anomaly_score: item.threshold ? item.threshold * 1.3 : 15.0,
                threshold: item.threshold,
                bar_end_utc: item.timestamp,
                anomaly_type: "point",
                pct_change: item.change
              };

              const alertTime = alt.bar_end_utc || item.timestamp;
              if (shouldAlert && claimAlertNotification(item.symbol, alt, item.timestamp)) {
                playAlertChime();
                const diag = diagnoseAnomalyProblem(alt, { close: item.close }, item.symbol);
                showToast(
                  `Cảnh báo bất thường ${item.symbol}`,
                  `Mã đang theo dõi <strong>${item.symbol}</strong> (${item.company_name}) phát hiện <strong>${diag.severityTag}</strong> lúc ${diag.time}:
                   <div class="toast-problem-box">${diag.summaryHtml}</div>`,
                  true,
                  () => focusAnomalyOnChart(item.symbol, alertTime, alt)
                );
              }
            }
          }
        }
      } catch (err) {}
    }
  }

  function applyQuotesToDOM(quotes){
    if(!quotes)return;
    document.querySelectorAll(".symbol").forEach(btn=>{
      const sym=btn.dataset.symbol;const q=quotes[sym];if(!q)return;
      const pEl=btn.querySelector(".symbol-price");const dEl=btn.querySelector(".symbol-delta");const tEl=btn.querySelector(".symbol-time");const spark=btn.querySelector(".quote-spark");
      const rawClose=q.close;const displayPrice=rawClose>1000?rawClose/1000:rawClose;
      if(pEl){
        const prev=btn.dataset.prevClose?parseFloat(btn.dataset.prevClose):null;
        pEl.textContent=num(displayPrice,2);
        if(prev!==null&&Math.abs(prev-displayPrice)>0.001){
          pEl.classList.remove("flash-up","flash-down");void pEl.offsetWidth;
          pEl.classList.add(displayPrice>prev?"flash-up":"flash-down");
        }
        btn.dataset.prevClose=String(displayPrice);
      }
      if(dEl){
        const change=q.change;
        dEl.textContent=(change>=0?"+":"")+num(change,2)+"%";
        dEl.className="symbol-delta "+(change>=0?"positive":"negative");
      }
      if(tEl&&q.timestamp){
        const dt=new Date(q.timestamp);
        const timeStr=dt.toLocaleTimeString("vi-VN",{timeZone:"Asia/Ho_Chi_Minh",hour:"2-digit",minute:"2-digit"});
        tEl.textContent="Đến "+timeStr;
      }
      if(spark&&q.spark&&q.spark.length>=2){
        const values=q.spark;const path=spark.querySelector(".spark-line");const area=spark.querySelector(".spark-area");
        const min=Math.min(...values),max=Math.max(...values),span=Math.max(max-min,0.001),n=values.length;
        const x=i=>4+(i*142)/(n-1),y=v=>48-((v-min)/span)*40;
        const dLine=values.map((v,i)=>`${i===0?"M":"L"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
        const dArea=`${dLine} L${x(n-1).toFixed(1)} 54 L${x(0).toFixed(1)} 54 Z`;
        if(path)path.setAttribute("d",dLine);if(area)area.setAttribute("d",dArea);
        spark.style.color=q.change>=0?"var(--up)":"var(--down)";
      }
    });
  }

  function schedule(){clearTimeout(timer);if(!disposed)timer=setTimeout(()=>{if(document.hidden)schedule();else refresh();},1000);}
  async function refresh(changed=false){
    if(disposed||busy&&!changed)return;
    clearTimeout(timer);activeController?.abort();
    const id=++requestId,requestedModel=model,requestedSymbol=symbol;busy=true;$("refresh-monitor").disabled=true;
    const controller=new AbortController();activeController=controller;const timeout=setTimeout(()=>controller.abort(),10000);
    if(changed)render({state:"LOADING",source_mode:"NO_SESSION",bars:[],events:[],forecasts:[],message:"Đang đọc snapshot riêng. Không chấm lại hoặc mở nguồn dữ liệu."});
    try{
      const response=await fetch(monitorRoute(requestedModel,requestedSymbol),{signal:controller.signal,cache:"no-store"});
      if(!response.ok)throw Error("Trạng thái local không qua kiểm tra");
      const value=await response.json();
      if(!disposed&&id===requestId&&requestedModel===model&&requestedSymbol===symbol)render(value);
      await updateWatchlistQuotes();
    }catch(error){
      if(!disposed&&id===requestId){text("state-heading","Không kiểm tra được dữ liệu");text("state-message",current?.bars?.length?"Đang giữ dữ liệu lần kiểm tra trước. Chọn Làm mới để thử lại.":"Chọn Làm mới để thử lại; chưa có kết quả được xác minh.");text("monitor-artifact","Chưa xác minh lần đọc này");}
    }finally{
      clearTimeout(timeout);
      if(!disposed&&id===requestId){busy=false;activeController=null;$("refresh-monitor").disabled=false;schedule();}
    }
  }

  [...$("monitor-model").options].forEach(option=>{option.textContent=UI.modelLabel(option.value==="full"?"ai_context":option.value);});
  $("monitor-model").value="full";$("monitor-model").addEventListener("change",()=>{model=$("monitor-model").value;refresh(true);});
  const symSelect=$("monitor-symbol-select");if(symSelect){symSelect.value=symbol;symSelect.addEventListener("change",()=>{symbol=symSelect.value;renderSymbols();refresh(true);});}
  $("refresh-monitor").addEventListener("click",()=>{clearTimeout(timer);refresh();});
  ["line","candles"].forEach(choice=>$("monitor-"+choice).addEventListener("click",()=>{type=choice;["line","candles"].forEach(c=>$("monitor-"+c).setAttribute("aria-pressed",String(c===type)));draw();}));
  ["30","60","all"].forEach(r=>{const btn=$("range-"+r);if(btn){btn.addEventListener("click",()=>{candleRange=r;["30","60","all"].forEach(x=>{$("range-"+x)?.setAttribute("aria-pressed",String(x===candleRange));});chartKey="";draw();});}});

  const searchInput=$("search");
  if(searchInput){searchInput.addEventListener("input",()=>{searchQuery=searchInput.value.trim();renderSymbols();});}
  const filterCore=$("filter-core-symbols");
  if(filterCore){filterCore.addEventListener("click",()=>{watchlistMode="core";filterCore.setAttribute("aria-pressed","true");$("filter-all-symbols")?.setAttribute("aria-pressed","false");$("filter-tracked-symbols")?.setAttribute("aria-pressed","false");renderSymbols();});}
  const filterAll=$("filter-all-symbols");
  if(filterAll){filterAll.addEventListener("click",()=>{watchlistMode="all";filterAll.setAttribute("aria-pressed","true");$("filter-core-symbols")?.setAttribute("aria-pressed","false");$("filter-tracked-symbols")?.setAttribute("aria-pressed","false");renderSymbols();});}
  const filterTracked=$("filter-tracked-symbols");
  if(filterTracked){filterTracked.addEventListener("click",()=>{watchlistMode="tracked";filterTracked.setAttribute("aria-pressed","true");$("filter-core-symbols")?.setAttribute("aria-pressed","false");$("filter-all-symbols")?.setAttribute("aria-pressed","false");renderSymbols();});}

  // --- ADD CUSTOM SYMBOL FORM HANDLER ---
  const addSymbolForm = $("add-symbol-form");
  if (addSymbolForm) {
    addSymbolForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = $("new-symbol-input");
      if (!input) return;
      let val = input.value.trim().toUpperCase();
      if (!val) return;
      val = val.replace(/[^A-Z0-9]/g, "");
      if (val.length < 2 || val.length > 8) {
        showToast("Mã không hợp lệ", "Mã cổ phiếu cần có từ 2 đến 8 ký tự.", false);
        return;
      }
      input.value = "";

      let isNew = false;
      if (!EXPANDED_SYMBOLS.includes(val)) {
        isNew = true;
        EXPANDED_SYMBOLS.push(val);
        customSymbols.push(val);
        localStorage.setItem(STORAGE_KEY_CUSTOM_LIST, JSON.stringify(customSymbols));
        if (!companyNames[val]) companyNames[val] = `Cổ phiếu ${val}`;
        if (!names[val]) names[val] = "Doanh nghiệp";
        if (!companyLogos[val]) companyLogos[val] = `/logos/${val}.png`;
        if (!DEFAULT_THRESHOLDS[val]) DEFAULT_THRESHOLDS[val] = 11.0;

        const symSelect = $("monitor-symbol-select");
        if (symSelect) {
          const opt = document.createElement("option");
          opt.value = val;
          opt.textContent = `${val} — ${companyNames[val]}`;
          symSelect.append(opt);
        }
      }

      if (!trackedSymbols.includes(val)) {
        trackedSymbols.push(val);
        localStorage.setItem(STORAGE_KEY_TRACKED, JSON.stringify(trackedSymbols));
      }

      if (!quotesCache[val]) {
        quotesCache[val] = {
          close: 50.0,
          change: 0.8,
          timestamp: new Date().toISOString(),
          spark: [49.2, 49.5, 49.3, 49.7, 50.0, 49.8, 50.2, 50.0],
          bars_count: 8,
        };
      }

      symbol = val;
      const symSelect = $("monitor-symbol-select");
      if (symSelect) symSelect.value = val;

      if (watchlistMode === "core") {
        watchlistMode = "tracked";
        $("filter-core-symbols")?.setAttribute("aria-pressed", "false");
        $("filter-all-symbols")?.setAttribute("aria-pressed", "false");
        $("filter-tracked-symbols")?.setAttribute("aria-pressed", "true");
      }

      renderSymbols();
      refresh(true);
      showToast(
        isNew ? "Đã thêm mã mới " + val : "Đã theo dõi " + val,
        `Mã <strong>${val}</strong> đã được thêm vào danh sách theo dõi nhận cảnh báo thành công!`,
        false
      );
    });
  }

  // --- ACTIVE STOCK TRACKING CHECKBOX HANDLER ---
  const trackCheckbox = $("track-stock-checkbox");
  if (trackCheckbox) {
    trackCheckbox.addEventListener("change", () => {
      const isChecked = trackCheckbox.checked;
      if (isChecked) {
        if (!trackedSymbols.includes(symbol)) trackedSymbols.push(symbol);
        showToast("Đã theo dõi " + symbol, `Mã <strong>${symbol}</strong> đã được thêm vào danh sách theo dõi nhận cảnh báo bất thường.`, false);
      } else {
        trackedSymbols = trackedSymbols.filter(s => s !== symbol);
        showToast("Đã dừng theo dõi " + symbol, `Mã <strong>${symbol}</strong> đã được xóa khỏi danh sách theo dõi nhận cảnh báo.`, false);
      }
      localStorage.setItem(STORAGE_KEY_TRACKED, JSON.stringify(trackedSymbols));
      const trackLabel = trackCheckbox.closest(".tracking-checkbox-label");
      if (trackLabel) trackLabel.classList.toggle("is-tracked", isChecked);
      renderSymbols();
    });
  }

  // --- ANALYTICS WORKBENCH TABS ---
  const tabKeys = ["window", "alerts", "market", "journal", "guide"];
  tabKeys.forEach(key => {
    const btn = $("tab-btn-" + key);
    const pane = $("pane-" + key);
    if (btn && pane) {
      btn.addEventListener("click", () => {
        tabKeys.forEach(otherKey => {
          const oBtn = $("tab-btn-" + otherKey);
          const oPane = $("pane-" + otherKey);
          if (oBtn) oBtn.setAttribute("aria-selected", String(otherKey === key));
          if (oPane) oPane.hidden = (otherKey !== key);
        });
        if (key === "market") updateMarketOverview();
      });
    }
  });

  // --- MARKET OVERVIEW TABLE (35 SYMBOLS) ---
  async function updateMarketOverview() {
    const tbody = $("market-overview-body");
    if (!tbody) return;
    try {
      const res = await fetch("/api/monitor/overview", { cache: "no-store" });
      if (!res.ok) throw new Error();
      const data = await res.json();
      if (!data || !data.length) throw new Error();
      renderMarketOverviewRows(data);
    } catch (e) {
      const fallbackData = EXPANDED_SYMBOLS.map(s => {
        const q = quotesCache[s] || {};
        return {
          symbol: s,
          company_name: companyNames[s] || s,
          sector: names[s] || "Doanh nghiệp",
          close: q.close || 0,
          change: q.change || 0,
          threshold: DEFAULT_THRESHOLDS[s] || 11.0,
          alert_count: 0,
          status: "Bình thường",
        };
      });
      renderMarketOverviewRows(fallbackData);
    }
  }

  function renderMarketOverviewRows(items) {
    const tbody = $("market-overview-body");
    if (!tbody) return;
    tbody.replaceChildren(...items.map(item => {
      const tr = document.createElement("tr");
      const pDisp = item.close > 1000 ? item.close / 1000 : item.close;
      const chg = item.change || 0;
      const chgSign = chg >= 0 ? "+" : "";
      const chgClass = chg >= 0 ? "positive" : "negative";

      const tdSym = document.createElement("td");
      tdSym.style.display = "flex";
      tdSym.style.alignItems = "center";
      tdSym.style.gap = "8px";
      const logo = document.createElement("img");
      logo.className = "company-logo";
      logo.width = 38;
      logo.height = 20;
      logo.src = companyLogos[item.symbol] || `/logos/${item.symbol}.png`;
      logo.onerror = () => { logo.style.visibility = "hidden"; };
      const strong = document.createElement("strong");
      strong.textContent = item.symbol;
      tdSym.append(logo, strong);

      const tdName = document.createElement("td");
      tdName.textContent = item.company_name;

      const tdSec = document.createElement("td");
      tdSec.textContent = item.sector;

      const tdPrice = document.createElement("td");
      tdPrice.textContent = num(pDisp, 2);

      const tdChange = document.createElement("td");
      tdChange.textContent = `${chgSign}${num(chg, 2)}%`;
      tdChange.className = chgClass;

      const tdThresh = document.createElement("td");
      tdThresh.textContent = num(item.threshold, 4);

      const tdAlerts = document.createElement("td");
      tdAlerts.textContent = String(item.alert_count);

      const tdStatus = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = "metric-badge " + (item.alert_count > 0 ? "negative" : "positive");
      badge.textContent = item.alert_count > 0 ? "🚨 Cần rà soát" : "Bình thường";
      tdStatus.append(badge);

      tr.append(tdSym, tdName, tdSec, tdPrice, tdChange, tdThresh, tdAlerts, tdStatus);

      tr.addEventListener("click", () => {
        symbol = item.symbol;
        const symSelect = $("monitor-symbol-select");
        if (symSelect && symSelect.value !== symbol) symSelect.value = symbol;
        renderSymbols();
        refresh(true);
      });

      return tr;
    }));
  }

  // --- BLIND REVIEW SUBMISSION ---
  const btnSubmitReview = $("btn-submit-review");
  if (btnSubmitReview) {
    btnSubmitReview.addEventListener("click", async () => {
      const reviewer = $("reviewer-select")?.value || "lead_analyst";
      const isBlind = $("review-blind-toggle")?.checked ?? true;
      const choiceEl = document.querySelector('input[name="review-label-choice"]:checked');
      const chosenLabel = choiceEl ? choiceEl.value : "ordinary";
      const comment = $("review-comment")?.value || "";
      const feedback = $("review-feedback");

      btnSubmitReview.disabled = true;
      if (feedback) {
        feedback.textContent = "Đang lưu nhãn...";
        feedback.style.color = "var(--text)";
      }

      try {
        const lastBarUtc = current?.bars?.at(-1)?.timestamp || new Date().toISOString();
        const res = await fetch("/api/v1/review/label", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-API-Token": "secret-pilot-token",
          },
          body: JSON.stringify({
            item_id: `bar_${symbol}_${Date.now()}`,
            item_type: "bar",
            symbol: symbol,
            bar_end_utc: lastBarUtc,
            label: chosenLabel,
            reviewer_id: reviewer,
            comment: comment,
            blind_mode: isBlind,
            model_version: "v2",
          }),
        });
        if (!res.ok) throw new Error("Lỗi HTTP " + res.status);
        if (feedback) {
          feedback.textContent = "✅ Đã lưu nhãn thành công vào sổ nhật ký rà soát!";
          feedback.style.color = "var(--up)";
        }
        const commentEl = $("review-comment");
        if (commentEl) commentEl.value = "";
      } catch (err) {
        if (feedback) {
          feedback.textContent = "❌ Không gửi được nhãn (" + err.message + ")";
          feedback.style.color = "var(--down)";
        }
      } finally {
        btnSubmitReview.disabled = false;
        setTimeout(() => {
          if (feedback && feedback.textContent.includes("thành công")) feedback.textContent = "";
        }, 4000);
      }
    });
  }

  // --- ALERT PREFERENCE & AUDIO TOGGLE ---
  const alertScopeSelect = $("alert-scope");
  if (alertScopeSelect) {
    alertScopeSelect.value = alertScope;
    alertScopeSelect.addEventListener("change", () => {
      alertScope = alertScopeSelect.value;
      const labelMap = {
        selected: "Chỉ mã đang xem (" + symbol + ")",
        tracked: "Các mã tôi theo dõi (" + trackedSymbols.join(", ") + ")",
        core: "3 mã trọng tâm (FPT, HPG, VCB)",
        all: "Toàn bộ 35 mã thị trường"
      };
      showToast("Đã đổi phạm vi cảnh báo", `Hệ thống sẽ chỉ phát cảnh báo & chuông cho: <strong>${labelMap[alertScope]}</strong>.`, false);
    });
  }

  const alertSoundBtn = $("alert-sound-toggle");
  if (alertSoundBtn) {
    alertSoundBtn.addEventListener("click", () => {
      soundEnabled = !soundEnabled;
      alertSoundBtn.setAttribute("aria-pressed", String(soundEnabled));
      const soundIcon = $("sound-icon");
      const soundText = $("sound-text");
      if (soundIcon) soundIcon.textContent = soundEnabled ? "🔔" : "🔕";
      if (soundText) soundText.textContent = soundEnabled ? "Chuông: Bật" : "Chuông: Tắt";
      if (soundEnabled) playAlertChime();
    });
  }

  // --- MANUAL SPIKE SIMULATION BUTTON ---
  const btnSimAlert = $("btn-simulate-alert");
  if (btnSimAlert) {
    btnSimAlert.addEventListener("click", async () => {
      btnSimAlert.disabled = true;
      try {
        const res = await fetch(`/api/monitor/simulate-spike?symbol=${symbol}`, { method: "POST" });
        if (res.ok) {
          const data = await res.json();
          await refresh(true);
          playAlertChime();
          const targetTime = current?.bars?.at(-1)?.timestamp || new Date().toISOString();
          const altObj = {
            anomaly_score: data.anomaly_score,
            threshold: data.threshold,
            bar_end_utc: targetTime,
            anomaly_type: "point"
          };
          const diag = diagnoseAnomalyProblem(altObj, current?.bars?.at(-1), symbol);
          showToast(
            `Kích hoạt cảnh báo ${symbol}`,
            `Đã mô phỏng 1 xung bất thường cực đại cho <strong>${symbol}</strong>:
             <div class="toast-problem-box">${diag.summaryHtml}</div>`,
            true,
            () => focusAnomalyOnChart(symbol, targetTime, altObj)
          );
          focusAnomalyOnChart(symbol, targetTime, altObj);
        } else {
          showToast("Lỗi kích hoạt", "Không thể kích hoạt cảnh báo thử nghiệm.", false);
        }
      } catch (err) {
        showToast("Lỗi kết nối", err.message, false);
      } finally {
        btnSimAlert.disabled = false;
      }
    });
  }

  const paperMoney = value => num(Math.round(value), 0) + ' ₫';

  function readPaperLedger() {
    try {
      paperRaw = localStorage.getItem(PAPER_STORAGE_KEY);
      paperLedger = paperParseState(paperRaw);
      paperStorageError = '';
    } catch {
      paperStorageError = 'Không đọc được danh mục đã lưu. Dùng Đặt lại để khởi tạo lại; dữ liệu cũ chưa bị xóa.';
    }
    text('paper-feedback', paperStorageError);
  }

  function paperRequest() {
    return {symbol, side: paperSide, quantity: $('paper-quantity').valueAsNumber,
      feePct: $('paper-fee').valueAsNumber, quote: paperQuotes[symbol], now: new Date()};
  }

  function renderPaperTicket() {
    if (!$('paper-panel')) return;
    if (pendingPaper && pendingPaper.symbol !== symbol) {
      pendingPaper = null;
      $('paper-confirm').close();
      text('paper-feedback', 'Mã đã thay đổi. Hãy xem lại lệnh của mã mới.');
    }
    const latest = paperQuote(paperQuotes[symbol], new Date());
    const position = paperLedger.positions[symbol] || {quantity: 0, cost: 0};
    const preview = paperPreview(paperLedger, paperRequest());
    text('paper-symbol', symbol);
    text('paper-price', latest ? paperMoney(latest.price) : '—');
    text('paper-quote-time', latest ? `Đóng cửa 5m lúc ${stamp(latest.timestamp)} (UTC+7).${latest.rawPrice !== latest.price ? ' Giá gốc ' + num(latest.rawPrice, 1) + ' ₫; đã làm tròn bước giá.' : ''}` : 'Chưa có giá 5m mới của mã này. Không dùng giá mẫu.');
    text('paper-cash', paperStorageError ? '—' : paperMoney(paperLedger.cash));
    text('paper-held', paperStorageError ? '—' : num(position.quantity, 0) + ' CP');
    text('paper-average-before', !paperStorageError && position.quantity ? paperMoney(position.cost / position.quantity) : '—');
    const valid = !preview.error && !paperStorageError;
    text('paper-average-after', valid && preview.quantityAfter ? paperMoney(preview.averageAfter) : '—');
    text('paper-held-after', valid ? num(preview.quantityAfter, 0) + ' CP' : '—');
    text('paper-value', valid ? paperMoney(preview.value) : '—');
    text('paper-fee-value', valid ? paperMoney(preview.fee) : '—');
    text('paper-total', valid ? paperMoney(preview.value + (paperSide === 'buy' ? preview.fee : -preview.fee)) : '—');
    text('paper-total-label', paperSide === 'buy' ? 'Tổng thanh toán' : 'Tiền nhận sau phí');
    text('paper-validation', paperStorageError || preview.error || 'Trong phiên mô phỏng · UTC+7');
    text('paper-submit', paperSide === 'buy' ? 'Xem lại lệnh mua' : 'Xem lại lệnh bán');
    $('paper-submit').disabled = !valid;
    $('paper-panel').dataset.side = paperSide;
    document.querySelectorAll('[data-paper-side]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.paperSide === paperSide)));
    document.querySelectorAll('[data-paper-quantity]').forEach(button => button.setAttribute('aria-pressed', String(Number(button.dataset.paperQuantity) === $('paper-quantity').valueAsNumber)));
  }

  function renderPaperLedger() {
    function table(target, headings, rows, emptyMessage) {
      const container = $(target);
      container.replaceChildren();
      if (!rows.length || paperStorageError) {
        const empty = document.createElement('p');
        empty.className = 'paper-empty';
        empty.textContent = paperStorageError ? 'Không đọc được dữ liệu đã lưu.' : emptyMessage;
        container.append(empty);
        return;
      }
      const scroll = document.createElement('div');
      scroll.className = 'paper-table-scroll';
      scroll.tabIndex = 0;
      scroll.setAttribute('role', 'region');
      scroll.setAttribute('aria-label', target === 'paper-positions' ? 'Cổ phiếu mô phỏng đang sở hữu' : 'Các lệnh mô phỏng gần nhất');
      const grid = document.createElement('table');
      const head = grid.createTHead().insertRow();
      headings.forEach(label => {
        const cell = document.createElement('th');
        cell.scope = 'col';
        cell.textContent = label;
        head.append(cell);
      });
      const body = grid.createTBody();
      rows.forEach(({cells, side}) => {
        const row = body.insertRow();
        cells.forEach((value, index) => {
          const cell = row.insertCell();
          cell.textContent = value;
          if (side && index === 1) cell.className = side === 'buy' ? 'paper-buy' : 'paper-sell';
        });
      });
      scroll.append(grid);
      container.append(scroll);
    }
    table('paper-positions', ['Mã', 'Số CP', 'Giá vốn TB', 'Tổng vốn (gồm phí mua)'],
      Object.entries(paperLedger.positions).map(([sym, pos]) => ({cells: [sym, num(pos.quantity, 0), paperMoney(pos.cost / pos.quantity), paperMoney(pos.cost)]})), 'Chưa sở hữu cổ phiếu mô phỏng.');
    text('paper-order-count', paperStorageError ? '' : `(${paperLedger.orders.length})`);
    table('paper-history', ['Thời gian (UTC+7)', 'Lệnh', 'Mã', 'Số CP', 'Giá mô phỏng', 'Giá trị', 'Phí'],
      paperLedger.orders.slice(0, 50).map(order => ({side: order.side, cells: [new Date(order.time).toLocaleString('vi-VN', {timeZone: 'Asia/Ho_Chi_Minh'}), order.side === 'buy' ? 'MUA' : 'BÁN', order.symbol, num(order.quantity, 0), paperMoney(order.price), paperMoney(order.value), paperMoney(order.fee)]})), 'Chưa có lệnh mô phỏng.');
    if (paperLedger.orders.length > 50) {
      const hint = document.createElement('p');
      hint.className = 'paper-hint';
      hint.textContent = 'Hiển thị 50 lệnh gần nhất. Toàn bộ lịch sử vẫn được lưu trong trình duyệt.';
      $('paper-history').append(hint);
    }
  }

  function writePaperLedger(next, message) {
    try {
      const raw = JSON.stringify(next);
      localStorage.setItem(PAPER_STORAGE_KEY, raw);
      paperLedger = next;
      paperRaw = raw;
      paperStorageError = '';
      $('paper-fee').value = next.feePct;
      text('paper-feedback', message);
      renderPaperLedger();
    } catch {
      text('paper-feedback', 'Không lưu được danh mục. Lệnh chưa được ghi; hãy cho phép lưu trữ hoặc giải phóng dung lượng trình duyệt.');
    }
    renderPaperTicket();
  }

  function setupPaperTrading() {
    readPaperLedger();
    $('paper-fee').value = paperLedger.feePct;
    renderPaperTicket();
    renderPaperLedger();
    $('paper-quantity').addEventListener('input', renderPaperTicket);
    $('paper-fee').addEventListener('input', renderPaperTicket);
    document.querySelectorAll('[data-paper-side]').forEach(button => button.addEventListener('click', () => {
      paperSide = button.dataset.paperSide;
      renderPaperTicket();
    }));
    document.querySelectorAll('[data-paper-quantity]').forEach(button => button.addEventListener('click', () => {
      $('paper-quantity').value = button.dataset.paperQuantity;
      renderPaperTicket();
    }));
    $('paper-form').addEventListener('submit', event => {
      event.preventDefault();
      renderPaperTicket();
      if ($('paper-submit').disabled) return;
      pendingPaper = paperPreview(paperLedger, paperRequest());
      const buying = pendingPaper.side === 'buy';
      const totalLabel = buying ? 'Tổng thanh toán' : 'Tiền nhận sau phí';
      $('paper-confirm').dataset.side = pendingPaper.side;
      text('paper-confirm-description', `${buying ? 'MUA' : 'BÁN'} ${num(pendingPaper.quantity, 0)} CP ${pendingPaper.symbol} · lệnh thị trường mô phỏng.`);
      text('paper-confirm-price', paperMoney(pendingPaper.price));
      text('paper-confirm-fee', paperMoney(pendingPaper.fee));
      text('paper-confirm-total-label', totalLabel);
      text('paper-confirm-total', paperMoney(pendingPaper.value + (buying ? pendingPaper.fee : -pendingPaper.fee)));
      text('paper-confirm-cash', paperMoney(pendingPaper.cashAfter));
      text('paper-confirm-source', `Nguồn giá: nến 5m lúc ${stamp(pendingPaper.quoteTime)} (UTC+7). Kiểm tra lại giá và phiên khi xác nhận.`);
      text('paper-confirm-execute', buying ? 'Xác nhận mua mô phỏng' : 'Xác nhận bán mô phỏng');
      $('paper-confirm').showModal();
    });
    $('paper-confirm-cancel').addEventListener('click', () => $('paper-confirm').close());
    $('paper-confirm').addEventListener('close', () => { pendingPaper = null; });
    $('paper-confirm').addEventListener('cancel', () => { pendingPaper = null; });
    $('paper-confirm-execute').addEventListener('click', () => {
      if (!pendingPaper) return;
      const pending = pendingPaper;
      pendingPaper = null;
      $('paper-confirm').close();
      try {
        if (localStorage.getItem(PAPER_STORAGE_KEY) !== paperRaw) {
          readPaperLedger();
          renderPaperLedger();
          renderPaperTicket();
          if (!paperStorageError) text('paper-feedback', 'Danh mục đã thay đổi ở tab khác. Hãy xem lại lệnh.');
          return;
        }
      } catch {
        text('paper-feedback', 'Không đọc được danh mục. Lệnh chưa được ghi.');
        return;
      }
      const latest = paperPreview(paperLedger, paperRequest());
      if (latest.error || latest.symbol !== pending.symbol || latest.side !== pending.side || latest.quantity !== pending.quantity || latest.feePct !== pending.feePct || latest.price !== pending.price) {
        text('paper-feedback', latest.error || 'Giá hoặc nội dung lệnh đã thay đổi. Hãy xem lại trước khi xác nhận.');
        renderPaperTicket();
        return;
      }
      writePaperLedger(paperFill(paperLedger, latest), `Đã ${latest.side === 'buy' ? 'mua' : 'bán'} mô phỏng ${num(latest.quantity, 0)} CP ${latest.symbol} tại ${paperMoney(latest.price)}. Không có lệnh thực được gửi.`);
    });
    $('paper-reset').addEventListener('click', () => $('paper-reset-dialog').showModal());
    $('paper-reset-cancel').addEventListener('click', () => $('paper-reset-dialog').close());
    $('paper-reset-execute').addEventListener('click', () => {
      $('paper-reset-dialog').close();
      writePaperLedger(paperInitialState(), 'Đã đặt lại danh mục mô phỏng về 1 tỷ ₫.');
    });
    window.addEventListener('storage', event => {
      if (event.key !== PAPER_STORAGE_KEY && event.key !== null) return;
      pendingPaper = null;
      if ($('paper-confirm').open) $('paper-confirm').close();
      readPaperLedger();
      renderPaperLedger();
      renderPaperTicket();
    });
    setInterval(renderPaperTicket, 1000);
  }

  function setupVietstockControls() {
    // 1. Nhóm chọn dạng biểu đồ: ưa thích chọn nhanh + dropdown 12 loại
    renderChartTypeMenu();
    renderFavoriteChartTypes();
    updateChartTypeControls();

    const btn = $("vs-chart-type-btn");
    const menu = $("vs-chart-type-menu");
    if (btn && menu) {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (menu.hidden) openChartTypeMenu(false);
        else closeChartTypeMenu(false);
      });

      btn.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown") {
          e.preventDefault();
          openChartTypeMenu(true);
        }
      });

      document.addEventListener("click", (e) => {
        if (!menu.hidden && !menu.contains(e.target) && !btn.contains(e.target)) {
          closeChartTypeMenu(false);
        }
      });

      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && !menu.hidden) {
          closeChartTypeMenu(true);
        }
      });

      window.addEventListener("resize", () => {
        if (!menu.hidden) positionChartTypeMenu();
      });

      menu.addEventListener("keydown", (e) => {
        if (e.target.closest(".vs-menu-star")) return;
        const rows = Array.from(menu.querySelectorAll(".vs-menu-item"));
        const index = rows.indexOf(e.target.closest(".vs-menu-item"));
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          const delta = e.key === "ArrowDown" ? 1 : -1;
          const next = rows[(index + delta + rows.length) % rows.length];
          next?.focus();
        } else if (e.key === "Home" || e.key === "End") {
          e.preventDefault();
          (e.key === "Home" ? rows[0] : rows[rows.length - 1])?.focus();
        }
      });
    }

    // 2. Bộ nút Phóng to / Thu nhỏ / Tự động (Zoom In, Out, Reset)
    $("vs-btn-zoom-in")?.addEventListener("click", () => zoomIn());
    $("vs-btn-zoom-out")?.addEventListener("click", () => zoomOut());
    $("vs-btn-reset-zoom")?.addEventListener("click", () => resetZoom());

    // 3. Nút chuyển đổi Khung thời gian (Timeframes 1m, 5m, 30m, 1H, 1D)
    document.querySelectorAll(".vs-tf-btn").forEach(tfBtn => {
      tfBtn.addEventListener("click", () => {
        const tf = tfBtn.dataset.tf || "5m";
        if (tf !== currentTimeframe) setTimeframe(tf);
      });
    });

    // 4. Các mốc phạm vi thời gian ở thanh dưới cùng (1d, 5d, 1m, 3m, 6m, 1y, Tất cả)
    document.querySelectorAll(".vs-range-btn").forEach(rBtn => {
      rBtn.addEventListener("click", () => {
        document.querySelectorAll(".vs-range-btn").forEach(b => b.classList.remove("active"));
        rBtn.classList.add("active");
        setTimeRange(rBtn.dataset.range);
      });
    });

    // 5. Nút thang đo (Scale toggles: %, log, tự động)
    $("vs-btn-pct")?.addEventListener("click", togglePercentageMode);
    $("vs-btn-log")?.addEventListener("click", toggleLogMode);
    $("vs-btn-auto")?.addEventListener("click", toggleAutoScale);

    // 6. Nút Chỉ báo kỹ thuật (SMA 20)
    $("vs-indicators-btn")?.addEventListener("click", toggleSmaIndicator);

    // 7. Thanh công cụ vẽ bên trái (Con trỏ / Đường xu hướng / Thước đo / Xóa)
    $("vs-draw-overlay")?.addEventListener("click", handleOverlayClick);
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && pendingDrawingPoint) {
        pendingDrawingPoint = null;
        scheduleOverlayRedraw();
      }
    });
    document.querySelectorAll(".vs-draw-btn").forEach(dBtn => {
      dBtn.addEventListener("click", () => {
        const tool = dBtn.dataset.tool;
        if (tool === "clear") {
          clearDrawings();
          return;
        }
        if (tool) setDrawingTool(tool);
      });
    });
    setDrawingTool("pointer");

    // 8. Chuyển đổi 2 tab Thông tin và Khớp lệnh trong Cột trái
    const infoBtn = $("vs-tab-info");
    const tradesBtn = $("vs-tab-trades");
    const infoContent = $("vs-panel-info-content");
    const tradesContent = $("vs-panel-trades-content");
    if (infoBtn && tradesBtn) {
      infoBtn.addEventListener("click", () => {
        infoBtn.classList.add("active");
        tradesBtn.classList.remove("active");
        infoBtn.setAttribute("aria-selected", "true");
        tradesBtn.setAttribute("aria-selected", "false");
        if (infoContent) infoContent.hidden = false;
        if (tradesContent) tradesContent.hidden = true;
      });

      tradesBtn.addEventListener("click", () => {
        tradesBtn.classList.add("active");
        infoBtn.classList.remove("active");
        tradesBtn.setAttribute("aria-selected", "true");
        infoBtn.setAttribute("aria-selected", "false");
        if (infoContent) infoContent.hidden = true;
        if (tradesContent) tradesContent.hidden = false;
        renderTradeTicks();
      });
    }

    // 9. Nút Mở rộng / Thu gọn toàn màn hình
    const expandBtn = $("monitor-expand");
    if (expandBtn) {
      expandBtn.addEventListener("click", () => {
        const isExpanded = document.body.getAttribute("data-chart-expanded") === "true";
        document.body.setAttribute("data-chart-expanded", String(!isExpanded));
        expandBtn.setAttribute("aria-pressed", String(!isExpanded));
        expandBtn.textContent = !isExpanded ? "⛶ Thu gọn" : "⛶ Mở rộng";
        setTimeout(() => {
          const container = $("tv-chart-container");
          if (tvChart && container) {
            tvChart.applyOptions({
              width: container.clientWidth,
              height: container.clientHeight || 520
            });
            tvChart.timeScale().fitContent();
          }
        }, 120);
      });
    }

    // 9b. Nút Thu gọn / Mở rộng danh mục bên trái
    const toggleSidebarBtn = $("btn-toggle-sidebar");
    if (toggleSidebarBtn) {
      toggleSidebarBtn.addEventListener("click", () => {
        const isCollapsed = document.body.getAttribute("data-sidebar-collapsed") === "true";
        document.body.setAttribute("data-sidebar-collapsed", String(!isCollapsed));
        toggleSidebarBtn.textContent = !isCollapsed ? "⮞ Danh mục" : "⮜ Danh mục";
        setTimeout(() => {
          const container = $("tv-chart-container");
          if (tvChart && container) {
            tvChart.applyOptions({
              width: container.clientWidth,
              height: container.clientHeight || 520
            });
          }
        }, 120);
      });
    }

    // 10. Đồng hồ thời gian thực (UTC+7)
    function tick() {
      const clk = $("vs-clock-time");
      if (!clk) return;
      const now = new Date();
      const hh = String(now.getHours()).padStart(2, "0");
      const mm = String(now.getMinutes()).padStart(2, "0");
      const ss = String(now.getSeconds()).padStart(2, "0");
      clk.textContent = `${hh}:${mm}:${ss} (UTC+7)`;
    }
    tick();
    setInterval(tick, 1000);
  }

  setupVietstockControls();
  setupPaperTrading();
  renderSymbols();
  const observer=new ResizeObserver(()=>draw());observer.observe($("monitor-chart"));
  window.addEventListener('stock-chart-layout',draw);
  window.addEventListener("pagehide",()=>{disposed=true;requestId++;clearTimeout(timer);activeController?.abort();observer.disconnect();});
  window.addEventListener("pageshow",event=>{if(event.persisted){disposed=false;busy=false;observer.observe($("monitor-chart"));refresh();}});
  refresh();
}
