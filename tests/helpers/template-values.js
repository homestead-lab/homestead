"use strict";
/* The values web/js puts into HTML with neither an escape nor a helper that
   returns HTML, and the ones escaped twice. tests/template-values.test.js runs
   this file on its own, with node --expose-internals: Node carries a JavaScript
   parser (acorn), so nothing has to be installed.

   For each value in a template that holds HTML, or that goes into innerHTML, it
   follows the value back - through names, parameters and their callers, maps and
   returns - to what it is made of. A number the page works out, a fixed text, an
   escaped value and a name ending in Html are fine; a name ending in Html is
   looked at where it gets its value. Anything it cannot follow is reported, so a
   gap here shows as a case to look at, never as a pass.

   What it does not look at: el["innerHTML"], srcdoc, createContextualFragment, an
   option or field ending in Html that is read and never set here, whether a
   .replace() that takes the five characters gives back the right text for them,
   an esc() inside a text that a component escapes itself (a chip's label), and
   encodeURIComponent() inside a quoted string of a handler. It takes x.length for
   a number, which is wrong when another cluster's answer holds an object of that
   shape: where a page shows the length of such a list and does nothing else with
   it, put it through esc(). */
const fs = require("node:fs");

const HTML = /<\/?[a-zA-Z!]|(?:^|\s)[\w-]+="|"\s*>|\/>|^\s*>|&[a-z]+;/;
const ESCAPES = new Set(["esc", "jsq", "safeHref", "encodeURIComponent", "Number", "parseInt", "parseFloat", "Boolean"]);
const SAFE_METHODS = new Set(["toFixed", "indexOf", "lastIndexOf", "findIndex", "includes", "startsWith", "endsWith", "some", "every", "has", "test",
  "getTime", "toISOString", "getFullYear", "charCodeAt", "toLocaleTimeString", "toLocaleDateString", "getUTCDay", "getDay", "getHours", "getDate"]);
const SAME_METHODS = new Set(["filter", "slice", "sort", "reverse", "trim", "toLowerCase", "toUpperCase", "flat", "values", "find", "at", "pop", "shift", "toSorted",
  "padStart", "padEnd", "split", "substring", "repeat", "toString", "toLocaleString", "trimEnd", "trimStart"]);
const isFn = n => n && /^(FunctionDeclaration|FunctionExpression|ArrowFunctionExpression)$/.test(n.type);
const htmlName = name => /(^h|H)tml$/.test(name || "");

/* The parser is Node's own and not part of what Node promises to keep, so it is
   tried first: "" when it answers as this file reads it, else what is wrong. */
const parser = () => require("internal/deps/acorn/acorn/dist/acorn").parse;
function parserProblem(find = parser) {
  const says = "Node changed, not the page: the JavaScript parser inside this Node";
  let parse;
  try { parse = find(); } catch { return `${says} is not where tests/helpers/template-values.js looks for it.`; }
  try {
    const at = parse('a = ({ b: [c] }) => `<i>${c?.d}</i>`;', { ecmaVersion: "latest", sourceType: "script", locations: true });
    const set = at.body[0].expression, fn = set.right, text = fn.body, value = text.expressions[0];
    if (at.type === "Program" && set.type === "AssignmentExpression" && fn.type === "ArrowFunctionExpression"
      && fn.params[0].properties[0].value.elements[0].name === "c" && text.quasis[0].value.raw === "<i>" && value.type === "ChainExpression"
      && value.expression.property.name === "d" && value.start === 26 && value.loc.start.line === 1) return "";
  } catch { /* said below */ }
  return `${says} answers in another shape than tests/helpers/template-values.js reads.`;
}

function analyse(sources) {
  const parse = parser();
  const files = [], globals = new Map(), windowProps = new Map();
  let seq = 0;
  class Scope { constructor(up, fn) { this.up = up; this.fn = fn; this.names = new Map(); }
    get(n) { return this.names.get(n) || (this.up ? this.up.get(n) : null); } }
  const globalScope = new Scope(null, null);
  const bind = (scope, name, props) => {
    let b = scope.names.get(name);
    if (!b) { b = { name, defs: [], calls: [], leaks: false, id: ++seq }; scope.names.set(name, b); }
    Object.assign(b, { ...props, defs: b.defs.concat(props.defs || []) });
    return b;
  };
  // A pattern's names, each with the path into the value it takes.
  const pattern = (node, take, at = []) => {
    if (!node) return;
    if (node.type === "Identifier") take(node.name, at, null);
    else if (node.type === "AssignmentPattern") pattern(node.left, (n, a, d) => take(n, a, d || (node.left.type === "Identifier" ? node.right : null)), at);
    else if (node.type === "ObjectPattern") for (const p of node.properties) p.type === "RestElement" ? pattern(p.argument, take, at)
      : pattern(p.value, take, [...at, p.computed ? null : p.key.name ?? String(p.key.value)]);
    else if (node.type === "ArrayPattern") node.elements.forEach((e, i) => e && (e.type === "RestElement" ? pattern(e.argument, take, [...at, ["rest"]]) : pattern(e, take, [...at, i])));
    else if (node.type === "RestElement") pattern(node.argument, take, at);
  };
  const kids = node => {
    const out = [];
    for (const k of Object.keys(node)) {
      if (k === "parent" || k === "scope") continue;
      const v = node[k];
      if (Array.isArray(v)) { for (const x of v) if (x && x.type) out.push(x); } else if (v && v.type) out.push(v);
    }
    return out;
  };
  const isVar = d => d.kind === "var";
  function declare(node, scope, fnScope) {
    node.scope = scope;
    if (node.type === "VariableDeclaration") {
      const loop = node.parent && /^For(Of|In)Statement$/.test(node.parent.type) && node.parent.left === node ? node.parent : null;
      for (const d of node.declarations) pattern(d.id, (name, at, dflt) => {
        const from = loop ? (loop.type === "ForOfStatement" ? { node: loop.right, at: ["*", ...at] } : { any: d }) : d.init ? { node: d.init, at } : null;
        bind(isVar(node) ? fnScope : scope, name, { ...(from ? {} : { unset: true }), defs: [...(from ? [from] : []), ...(dflt ? [{ node: dflt, at: [] }] : [])] });
      });
    }
    if (node.type === "FunctionDeclaration") bind(scope, node.id.name, { defs: [{ node, at: [] }] });
    if (node.type === "ClassDeclaration") bind(scope, node.id.name, { defs: [{ any: node }] });
    let inner = scope, innerFn = fnScope;
    if (isFn(node)) {
      inner = innerFn = new Scope(scope, node);
      if (node.type === "FunctionExpression" && node.id) bind(inner, node.id.name, { defs: [{ node, at: [] }] });
      node.params.forEach((p, i) => pattern(p, (name, at, dflt) => bind(inner, name, { param: { fn: node, i, at, dflt, rest: p.type === "RestElement" } })));
      node.inner = inner;
    } else if (/^(BlockStatement|ForStatement|ForOfStatement|ForInStatement|SwitchStatement)$/.test(node.type) && !(node.parent && isFn(node.parent))) inner = new Scope(scope, scope.fn);
    if (node.type === "CatchClause") { inner = new Scope(scope, scope.fn); if (node.param) pattern(node.param, name => bind(inner, name, { defs: [{ any: node }] })); }
    for (const k of kids(node)) { k.parent = node; declare(k, inner, innerFn); }
  }
  const all = [];
  for (const { file, text } of sources) {
    const ast = parse(text, { ecmaVersion: "latest", sourceType: "script", locations: true });
    files.push({ file, text, ast });
    ast.file = file; ast.text = text;
    declare(ast, globalScope, globalScope);
  }
  const fileOf = n => { while (n.parent) n = n.parent; return n; };
  const src = n => fileOf(n).text.slice(n.start, n.end).replace(/\s+/g, " ");
  const walk = (n, f) => { f(n); for (const k of kids(n)) walk(k, f); };
  for (const { ast } of files) walk(ast, n => all.push(n));
  // Assignments to names and to window.x (or root.x) count as definitions.
  const rootName = n => n.type === "Identifier" && ["window", "root", "global", "globalThis", "self"].includes(n.name);
  for (const n of all) {
    if (n.type !== "AssignmentExpression") continue;
    if (n.left.type === "Identifier") { const b = n.scope.get(n.left.name); if (b) b.defs.push({ node: n.right, at: [] }); else bind(globalScope, n.left.name, { defs: [{ node: n.right, at: [] }] }); }
    else if (/Pattern$/.test(n.left.type)) pattern(n.left, (name, at) => { const b = n.scope.get(name); if (b) b.defs.push({ node: n.right, at }); });
    else if (n.left.type === "MemberExpression" && !n.left.computed && rootName(n.left.object) && !(n.right.type === "Identifier" && n.scope.get(n.right.name) === globalScope.names.get(n.left.property.name) && globalScope.names.has(n.right.name)))
      bind(globalScope, n.left.property.name, { defs: [{ node: n.right, at: [] }] });
  }
  // for (n of rows) and for (n in row) set a name that is already there.
  for (const n of all) if (/^For(Of|In)Statement$/.test(n.type) && n.left.type !== "VariableDeclaration")
    pattern(n.left, (name, at) => { const b = n.scope.get(name); if (b) b.defs.push(n.type === "ForOfStatement" ? { node: n.right, at: ["*", ...at] } : { any: n }); });
  // What is put into a list or an object later counts too: x.push(v), x[k] = v, x.a.b = v.
  const later = new Map();                             // key -> values set through a parameter or a call's result
  const wrap = (path, value, at) => path.reduceRight((v, key) => key === null
    ? { type: "ArrayExpression", elements: [v], loose: true, start: at.start, end: at.end, loc: at.loc, parent: at, scope: at.scope }
    : { type: "ObjectExpression", properties: [{ type: "Property", key: { type: "Identifier", name: key }, value: v }], start: at.start, end: at.end, loc: at.loc, parent: at, scope: at.scope }, value);
  const putInto = (target, tail, value, at) => {
    const way = [...tail];
    let n = target;
    for (;;) {
      if (n.type === "ChainExpression") n = n.expression;
      else if (n.type === "MemberExpression") { way.unshift(n.computed && n.property.type !== "Literal" ? null : String(n.property.name ?? n.property.value)); n = n.object; }
      else break;
    }
    if (way.at(0) !== undefined && n.type === "Identifier") {
      const b = rootName(n) ? null : n.scope.get(n.name);
      const own = b && !b.param && b.defs.every(d => d.node && !d.at.length && (d.node.start === d.node.end || /^(ObjectExpression|ArrayExpression|NewExpression|Literal|CallExpression)$/.test(d.node.type)));
      if (b && !b.param) b.defs.push({ node: wrap(way, value, at), at: [] });
      if (own && b.defs[0].node.type !== "CallExpression") return;
    }
    // Through another name for the object: found again by the key alone.
    const last = way.findLastIndex(k => k !== null);
    if (last >= 0) { const key = way[last]; if (!later.has(key)) later.set(key, []); later.get(key).push(wrap(way.slice(last + 1), value, at)); }
  };
  for (const n of all) {
    if (n.type === "AssignmentExpression" && n.left.type === "MemberExpression" && !rootName(n.left.object)) putInto(n.left, [], n.right, n);
    if (n.type === "CallExpression" && n.callee.type === "MemberExpression" && !n.callee.computed) {
      const m = n.callee.property.name;
      if (m === "push" || m === "unshift") for (const a of n.arguments) a.type === "SpreadElement"
        ? putInto(n.callee.object, [], a.argument, n) : putInto(n.callee.object, [null], a, n);
      if (m === "assign" && n.callee.object.name === "Object" && n.arguments.length > 1) for (const from of n.arguments.slice(1)) {
        if (from.type === "ObjectExpression") for (const p of from.properties) { if (p.type === "Property" && !p.computed && !(n.arguments[0].type === "ObjectExpression")) putInto(n.arguments[0], [p.key.name ?? String(p.key.value)], p.value, n); }
        else if (from.type !== "SpreadElement" && n.arguments[0].type !== "ObjectExpression") putInto(n.arguments[0], [], from, n);
      }
      if (m === "set" && n.arguments.length === 2) putInto(n.callee.object, [null], { type: "ArrayExpression", elements: [n.arguments[0], n.arguments[1]], start: n.start, end: n.end, loc: n.loc, parent: n, scope: n.scope }, n);
    }
  }
  /* Where a value comes from: [{node, env}] or null when it isn't known. `at` is the
     path still to walk into it: a key, an index, "*" for any element. */
  const unparen = n => { while (n && (n.type === "ChainExpression" || n.type === "ParenthesizedExpression")) n = n.expression; return n; };
  const returnsOf = fn => {
    if (fn.returns) return fn.returns;
    if (fn.type === "ArrowFunctionExpression" && fn.body.type !== "BlockStatement") return fn.returns = [fn.body];
    const out = [];
    (function go(n) { if (isFn(n)) return; if (n.type === "ReturnStatement" && n.argument) out.push(n.argument); kids(n).forEach(go); })(fn.body);
    return fn.returns = out;
  };
  const UNKNOWN = null;
  const MOST = 200;                                    // more places than this is as good as not known
  const each = (list, f) => {
    const out = new Map();
    for (const x of list) {
      const r = f(x);
      if (r === UNKNOWN) return UNKNOWN;
      for (const o of r) out.set(idOf(o.node) + envKey(o.env), o);
      if (out.size > MOST) return UNKNOWN;
    }
    return [...out.values()];
  };
  const ids = new Map(), idOf = n => { if (!ids.has(n)) ids.set(n, ids.size); return ids.get(n); };
  const busy = new Set();
  let depth = 0, cycles = 0;
  const guard = (key, f, cycle) => { if (busy.has(key) || depth > 60) { cycles++; return cycle; } busy.add(key); depth++; try { return f(); } finally { busy.delete(key); depth--; } };

  // Functions an expression can be: [{fn, env}] or UNKNOWN.
  function fnsOf(node, env) {
    const vs = origins(node, env, []);
    if (!vs) return UNKNOWN;
    const out = vs.filter(v => isFn(v.node)).map(v => ({ fn: v.node, env: v.env }));
    return out.length ? out : UNKNOWN;
  }
  const bindingOrigins = (b, env, at) => guard("b" + b.id + "/" + JSON.stringify(at) + envKey(env), () => {
    if (b.param) {
      const p = b.param, frame = findFrame(env, p.fn), way = [...p.at, ...at];
      let from;
      if (frame) {
        if (frame.values && frame.values[p.i]) { const v = frame.values[p.i]; from = v === "safe" ? [] : each(v, o => origins(o.node, o.env, [...(o.at || []), ...way])); }
        else if (p.rest || (frame.args || []).some((a, i) => i <= p.i && a.type === "SpreadElement")) from = UNKNOWN;
        else { const a = (frame.args || [])[p.i]; from = a ? origins(a, frame.from, way) : []; }
      } else from = callerOrigins(p, way, env);
      if (from === UNKNOWN) return UNKNOWN;
      const d = p.dflt ? origins(p.dflt, env, at) : [];
      // `= {}` for the whole parameter gives nothing further in.
      return d === UNKNOWN ? UNKNOWN : from.concat(d);
    }
    if (!b.defs.length) return [];
    return each(b.defs, d => d.any ? UNKNOWN : origins(d.node, env, [...d.at, ...at]));
  }, []);
  function envKey(env) { let s = ""; while (env) { s += "|" + env.id; env = env.up; } return s; }
  const findFrame = (env, fn) => { while (env) { if (env.fn === fn) return env; env = env.up; } return null; };
  let frames = 0; const frameMemo = new Map();
  const frame = (fn, args, from, up, values) => { const k = values ? null : fn.start + fileOf(fn).file + "@" + (args[0] ? args[0].start + fileOf(args[0]).file : "-") + args.length + envKey(from) + ">" + envKey(up);
    if (k && frameMemo.has(k)) return frameMemo.get(k); const f = { fn, args, from, up, values, id: ++frames }; if (k) frameMemo.set(k, f); return f; };
  /* A parameter with no known call: every call of its function in the pages. */
  const callsOf = new Map();
  const LIST_CALLS = new Set(["map", "flatMap", "forEach", "filter", "find", "some", "every", "findIndex"]);
  function callerOrigins(p, way) {
    const call = p.fn.parent;
    if (call && call.type === "CallExpression" && call.arguments[1] === p.fn && src(call.callee) === "Array.from" && p.i === 1) return way.length ? UNKNOWN : [];
    if (call && call.type === "CallExpression" && call.arguments[0] === p.fn && call.callee.type === "MemberExpression" && LIST_CALLS.has(call.callee.property.name) && !p.rest) {
      if (p.i === 1) return way.length ? UNKNOWN : [];
      return p.i === 0 ? origins(call.callee.object, null, ["*", ...way]) : UNKNOWN;
    }
    if (!p.fn.callers) return UNKNOWN;
    if (p.rest || p.fn.escapes || !p.fn.callers.length) return UNKNOWN;
    return each(p.fn.callers, c => {
      if (c.args.some((a, i) => i <= p.i && a.type === "SpreadElement")) return UNKNOWN;
      const a = c.args[p.i];
      return a ? origins(a, null, way) : [];
    });
  }
  const isArrayMethod = new Set(["map", "flatMap"]);
  function callbackValues(node, env, extra = []) {     // arr.map(fn): what fn returns
    const cb = node.arguments[0], obj = node.callee.object;
    const fns = fnsOf(cb, env); if (!fns) return UNKNOWN;
    return fns.map(({ fn, env: e }) => ({ fn, env: frame(fn, [], env, e, [[{ node: obj, env, at: ["*"] }], "safe"]) }));
  }
  const known = new Map();
  let steps = 0;                                       // work left for one value: past it, not known
  const nested = (fn, env) => { let deep = 0; for (let e = env; e; e = e.from) { if (e.fn === fn) return "again"; deep++; } return deep > 6 ? "deep" : ""; };
  function origins(node, env, at) {
    node = unparen(node);
    if (!node) return [];
    if (depth > 60 || at.length > 7 || ++steps > 4000) return UNKNOWN;
    const key = idOf(node) + envKey(env) + "/" + JSON.stringify(at);
    if (known.has(key)) return known.get(key);
    const before = cycles, found = look(node, env, at);
    if (cycles === before && steps <= 4000) known.set(key, found);
    return found;
  }
  function look(node, env, at) {
    depth++;
    try {
      const T = node.type, [head, ...rest] = at;
      if (T === "Identifier") {
        if (node.name === "undefined") return [];
        const b = node.scope.get(node.name);
        if (!b) return at.length ? UNKNOWN : [{ node, env }];
        const o = bindingOrigins(b, env, at);
        return o === UNKNOWN ? UNKNOWN : o;
      }
      if (T === "ConditionalExpression") return each([node.consequent, node.alternate], n => origins(n, env, at));
      if (T === "LogicalExpression") return each(node.operator === "&&" ? [node.right] : [node.left, node.right], n => origins(n, env, at));
      if (T === "AssignmentExpression") return origins(node.right, env, at);
      if (T === "SequenceExpression") return origins(node.expressions.at(-1), env, at);
      if (T === "AwaitExpression") return origins(node.argument, env, at);
      if (T === "MemberExpression") {
        if (node.computed && !(node.property.type === "Literal")) return origins(node.object, env, ["*", ...at]);
        const key = node.computed ? node.property.value : node.property.name;
        if (rootName(node.object) && !node.object.scope.get(node.object.name)?.defs.length && globalScope.names.has(key)) return bindingOrigins(globalScope.names.get(key), env, at);
        if (key === "length") return at.length ? UNKNOWN : [];
        return origins(node.object, env, [key, ...at]);
      }
      if (T === "CallExpression") {
        const c = unparen(node.callee);
        if (c.type === "MemberExpression" && !c.computed) {
          const m = c.property.name;
          if (isArrayMethod.has(m) && node.arguments[0]) {
            const cbs = callbackValues(node, env);
            if (cbs) { if (!at.length) return [{ node, env }];
              return each(cbs, ({ fn, env: e }) => each(returnsOf(fn), r => origins(r, e, m === "flatMap" ? at : rest))); }
          }
          if (["filter", "slice", "sort", "reverse", "concat", "toSorted"].includes(m) && at.length)
            return each([c.object, ...(m === "concat" ? node.arguments : [])], n => origins(n, env, at));
          if (["find", "at", "pop", "shift"].includes(m)) return origins(c.object, env, ["*", ...at]);
          if (m === "flat" && at.length) return origins(c.object, env, ["*", ...at]);
          if (c.object.type === "Identifier" && c.object.name === "Object" && at.length && node.arguments[0]) {
            if (m === "entries" && head !== undefined) return rest[0] === 0 ? UNKNOWN : origins(node.arguments[0], env, ["*", ...rest.slice(1)]);
            if (m === "values") return origins(node.arguments[0], env, ["*", ...rest]);
            if (m === "freeze") return origins(node.arguments[0], env, at);
            if (m === "assign") return each(node.arguments, a => origins(a, env, at));
          }
          if (m === "get" && at.length === 0 || m === "get") { const o = origins(c.object, env, ["*", 1, ...at]); if (o && o.length) return o; }
        }
        if (c.type === "Identifier" && ESCAPES.has(c.name)) return at.length ? UNKNOWN : [{ node, env }];
        const fns = fnsOf(c, env);
        if (fns) return each(fns, ({ fn, env: e }) => { const n = nested(fn, env); if (n) { cycles++; return n === "again" ? [] : UNKNOWN; } const f = frame(fn, node.arguments, env, e);
          return guard("r" + f.id + JSON.stringify(at), () => each(returnsOf(fn), r => origins(r, f, at)), []); });
        return at.length ? UNKNOWN : [{ node, env }];
      }
      if (T === "NewExpression" && node.callee.name && ["Map", "Set"].includes(node.callee.name)) return node.arguments[0] ? origins(node.arguments[0], env, at) : at.length ? UNKNOWN : [];
      if (!at.length) return [{ node, env }];
      if (T === "ObjectExpression") {
        const out = []; let hit = false;
        for (const p of node.properties) {
          if (p.type === "SpreadElement") { if (hit && head !== "*") continue; const o = origins(p.argument, env, at); if (o === UNKNOWN) { out.push(UNKNOWN); } else out.push(...o); continue; }
          const key = p.computed ? null : p.key.name ?? String(p.key.value);
          if (head === "*" || key === null || key === String(head)) { if (key === String(head)) { out.length = 0; hit = true; } const o = origins(p.value, env, rest); if (o === UNKNOWN) out.push(UNKNOWN); else out.push(...o); }
        }
        if (typeof head === "string" && later.has(head) && !/^(CallExpression|ArrayExpression|ReturnStatement|ArrowFunctionExpression|NewExpression)$/.test(node.parent?.type)) for (const v of later.get(head)) { const o = origins(v, null, rest); if (o === UNKNOWN) out.push(UNKNOWN); else out.push(...o); }
        return out.includes(UNKNOWN) ? UNKNOWN : out;
      }
      if (T === "ArrayExpression") {
        if (typeof head === "string" && head !== "*") return UNKNOWN;
        if (Array.isArray(head)) return UNKNOWN;
        const spread = node.elements.some(e => e && e.type === "SpreadElement");
        const els = head === "*" || spread || node.loose ? node.elements : [node.elements[head]];
        return each(els.filter(Boolean), e => e.type === "SpreadElement" ? origins(e.argument, env, ["*", ...rest]) : origins(e, env, rest));
      }
      if (T === "Literal" || T === "TemplateLiteral") return typeof node.value === "string" || T === "TemplateLiteral" ? (head === "*" || typeof head === "number" ? [{ node, env }] : UNKNOWN) : [];
      return UNKNOWN;
    } finally { depth--; }
  }
  // Every call of each named function; one passed around as a value "escapes".
  for (const n of all) if (isFn(n)) n.callers = [];
  const nameUses = all.filter(n => (n.type === "Identifier") && n.scope);
  const direct = b => b ? b.defs.filter(d => d.node && isFn(unparen(d.node)) && !d.at.length).map(d => unparen(d.node)) : [];
  for (const n of nameUses) {
    const p = n.parent;
    if (p.type === "MemberExpression" && p.property === n && !p.computed) {
      if (p.parent.type === "CallExpression" && p.parent.callee === p) {
        steps = 0;
        const os = origins(p, null, []);
        for (const o of os || []) if (isFn(o.node)) o.node.callers.push({ args: p.parent.arguments });
      }
      continue;
    }
    if (p.type === "Property" && p.key === n && !p.shorthand) continue;
    const b = n.scope.get(n.name);
    if (!b || p.type === "FunctionDeclaration" && p.id === n || p.type === "VariableDeclarator" && p.id === n) continue;
    const fns = direct(b);
    if (!fns.length) continue;
    if (p.type === "CallExpression" && p.callee === n) fns.forEach(f => f.callers.push({ args: p.arguments }));
    else if (p.type === "Property" || p.type === "AssignmentExpression") continue;
    else fns.forEach(f => { f.escapes = true; });
  }

  // A handler written into a page calls a function too, with values not seen here.
  const handled = new Set();
  for (const n of all) for (const t of n.type === "TemplateElement" ? [n.value.raw] : n.type === "Literal" && typeof n.value === "string" ? [n.value] : [])
    for (const [, name] of t.matchAll(/([A-Za-z_$][\w$]*)\(/g)) handled.add(name);
  for (const name of handled) for (const f of direct(globalScope.names.get(name))) f.escapes = true;

  /* The parts of a value that could be text nobody escaped: [] when there are none. */
  const NUM = new Set(["-", "*", "/", "%", "**", "|", "&", "^", "<<", ">>", ">>>", "<", ">", "<=", ">=", "==", "===", "!=", "!==", "in", "instanceof"]);
  const numeric = (n, env) => { n = unparen(n);
    return n.type === "Literal" ? typeof n.value === "number" : n.type === "BinaryExpression" ? n.operator === "+" ? numeric(n.left, env) && numeric(n.right, env) : NUM.has(n.operator)
      : n.type === "UnaryExpression" ? n.operator !== "typeof" : n.type === "MemberExpression" ? !n.computed && n.property.name === "length"
      : n.type === "CallExpression" ? (n.callee.type === "Identifier" && ["Number", "parseInt", "parseFloat"].includes(n.callee.name)) || (n.callee.type === "MemberExpression" && n.callee.object.name === "Math")
      : n.type === "Identifier" ? (() => { const b = n.scope.get(n.name); return !!b && !b.param && b.defs.length > 0 && b.defs.every(d => d.node && !d.at.length && d.node !== n && guard("n" + b.id, () => numeric(d.node, env), true)); })()
      : n.type === "ConditionalExpression" ? numeric(n.consequent, env) && numeric(n.alternate, env) : n.type === "LogicalExpression" ? numeric(n.left, env) && numeric(n.right, env) : false; };
  // A name set once, or a parameter never set again, is a number after `if (typeof name !== "number") return` earlier in its function.
  const leaves = n => /^(Return|Throw)Statement$/.test((n.type === "BlockStatement" ? n.body.at(-1) : n)?.type);
  const checkedNumber = n => {
    const b = n.type === "Identifier" && n.scope ? n.scope.get(n.name) : null;
    if (!b || b.unset || b.defs.length > (b.param ? 0 : 1)) return false;
    const checks = s => s.type === "IfStatement" && s.test.type === "BinaryExpression" && s.test.operator === "!==" && s.test.right.value === "number"
      && s.test.left.type === "UnaryExpression" && s.test.left.operator === "typeof" && s.test.left.argument.type === "Identifier"
      && s.test.left.argument.scope.get(s.test.left.argument.name) === b && leaves(s.consequent);
    for (let at = n; at.parent && !isFn(at); at = at.parent)
      if (at.parent.type === "BlockStatement" && at.parent.body.some(s => s.end <= at.start && checks(s))) return true;
    return false;
  };
  // .replace(/[&<>"']/g, ...): an escape is one that takes all five characters.
  const escaping = n => n.type === "Literal" && n.regex && n.regex.flags.includes("g") && /^\[[^\]]*\]$/.test(n.regex.pattern) && [..."&<>\"'"].every(c => n.regex.pattern.includes(c));
  const isHtml = n => n.type === "TemplateLiteral" && n.quasis.some(q => HTML.test(q.value.raw));
  function raw(node, env) {
    node = unparen(node);
    if (!node) return [];
    if (++steps > 8000) return [node];
    const T = node.type, many = ns => ns.flatMap(n => raw(n, env));
    if (T === "Literal") return [];
    if (T === "TemplateLiteral") return isHtml(node) ? [] : many(node.expressions);
    if (T === "ConditionalExpression") return many([node.consequent, node.alternate]);
    if (T === "LogicalExpression") return node.operator === "&&" ? raw(node.right, env) : many([node.left, node.right]);
    if (T === "UnaryExpression" || T === "UpdateExpression") return [];
    if (T === "BinaryExpression") return node.operator === "+" ? (numeric(node, env) ? [] : many([node.left, node.right])) : [];
    if (T === "AssignmentExpression") return node.operator === "=" || node.operator === "+=" ? raw(node.right, env) : [];
    if (T === "SequenceExpression") return raw(node.expressions.at(-1), env);
    if (T === "AwaitExpression") return raw(node.argument, env);
    if (T === "ArrayExpression") return many(node.elements.filter(Boolean).map(e => e.type === "SpreadElement" ? e.argument : e));
    if (numeric(node, env) || checkedNumber(node)) return [];
    if (T === "Identifier" || T === "MemberExpression") {
      const name = T === "Identifier" ? node.name : node.computed ? "" : node.property.name;
      if (name === "undefined" || htmlName(name)) return [];
      const os = origins(node, env, []);
      if (os === UNKNOWN || (!os.length && T === "MemberExpression")) return [node];
      return os.some(o => o.node === node) ? [node] : os.some(o => guard("w" + o.node.start + fileOf(o.node).file + envKey(o.env), () => raw(o.node, o.env), []).length) ? [node] : [];
    }
    if (T === "CallExpression") {
      const c = unparen(node.callee);
      if (c.type === "Identifier" && (ESCAPES.has(c.name) || htmlName(c.name))) return [];
      if (c.type === "MemberExpression" && !c.computed) {
        const m = c.property.name, o = c.object;
        if (SAFE_METHODS.has(m) || htmlName(m) || o.name === "Math" || (o.name === "CSS" && m === "escape") || (o.name === "Date" && m === "now")) return [];
        if (m === "join") return raw(o, env).concat(node.arguments[0] ? raw(node.arguments[0], env) : []);
        if (m === "from" && o.name === "Array" && node.arguments[1]) { const cbs = fnsOf(node.arguments[1], env); return cbs && !cbs.some(c => returnsOf(c.fn).some(r => raw(r, c.env).length)) ? [] : [node]; }
        if ((m === "padStart" || m === "padEnd") && o.type === "CallExpression" && o.callee.name === "String") return raw(o.arguments[0], env).length ? [node] : [];
        if (isArrayMethod.has(m)) { const cbs = callbackValues(node, env); if (cbs) return cbs.flatMap(({ fn, env: e }) => guard("m" + e.id, () => returnsOf(fn).flatMap(r => raw(r, e)), [])).length
          ? cbs.flatMap(({ fn, env: e }) => returnsOf(fn).flatMap(r => raw(r, e))) : []; }
        if (SAME_METHODS.has(m)) { if (m === "find" || m === "at" || m === "pop" || m === "shift") { const os = origins(node, env, []); return os && !os.some(x => x.node === node) && !os.some(x => raw(x.node, x.env).length) ? [] : [node]; } return raw(o, env).length ? [node] : []; }
        if (m === "replace" && escaping(node.arguments[0])) return [];
        if (m === "replace" || m === "replaceAll") return raw(o, env).length || raw(node.arguments[1], env).length ? [node] : [];
        if (m === "concat") return many([o, ...node.arguments]);
      }
      if (c.type === "Identifier" && c.name === "String") return raw(node.arguments[0], env);
      const fns = fnsOf(c, env);
      if (!fns) return [node];
      const bad = fns.some(({ fn, env: e }) => { const n = nested(fn, env); if (n) return n !== "again"; const f = frame(fn, node.arguments, env, e); return guard("c" + f.id, () => returnsOf(fn).some(r => raw(r, f).length), false); });
      return bad ? [node] : [];
    }
    if (isFn(node)) return [];
    return [node];
  }

  /* A value that came in through a parameter is the caller's to escape: found
     again at the calls, down to the value itself when it is written there. */
  const words = way => way.length ? ` > ${way.map(k => k === "*" ? "each" : Array.isArray(k) ? "rest" : k).join(".")}` : "";
  const bad = (node, way) => { steps = 0; const os = origins(node, null, way); return os === UNKNOWN || (!os.length && way.length > 0 && unparen(node).type !== "Literal") || os.some(o => raw(o.node, o.env).length); };
  function blame(node, way, tried = new Set()) {
    node = unparen(node);
    if (!node) return [];
    const key = idOf(node) + JSON.stringify(way);
    if (tried.has(key)) return [];
    tried.add(key);
    const T = node.type, [head, ...rest] = way, go = (n, w) => blame(n, w, tried);
    if (T === "Identifier") {
      const b = node.scope && node.scope.get(node.name);
      if (b && b.param && !b.defs.length) {
        const p = b.param, call = p.fn.parent, inner = [...p.at, ...way];
        if (call && call.type === "CallExpression" && call.arguments[0] === p.fn && call.callee.type === "MemberExpression" && isArrayMethod.has(call.callee.property.name) && p.i === 0) return go(call.callee.object, ["*", ...inner]);
        if (!p.rest && !p.fn.escapes && p.fn.callers?.length && !p.fn.callers.some(c => c.args.some(a => a.type === "SpreadElement"))) {
          const found = p.fn.callers.flatMap(c => c.args[p.i] && bad(c.args[p.i], inner) ? go(c.args[p.i], inner) : []);
          if (found.length) return found;
        }
        return [{ node, way }];
      }
      if (b && !b.param && b.defs.length && b.defs.every(d => d.node)) {
        const found = b.defs.flatMap(d => bad(d.node, [...d.at, ...way]) ? go(d.node, [...d.at, ...way]) : []);
        if (way.length && found.length) return found;
      }
      return !way.length && !raw(node, null).length ? [] : [{ node, way }];
    }
    if (!way.length) { const leaves = raw(node, null); return leaves.flatMap(l => l === node || !(l.type === "Identifier") ? [{ node: l, way: [] }] : go(l, [])); }
    if (T === "ConditionalExpression") return [node.consequent, node.alternate].flatMap(n => bad(n, way) ? go(n, way) : []);
    if (T === "LogicalExpression") return (node.operator === "&&" ? [node.right] : [node.left, node.right]).flatMap(n => bad(n, way) ? go(n, way) : []);
    if (T === "ObjectExpression") return node.properties.flatMap(p => p.type === "SpreadElement" ? (bad(p.argument, way) ? go(p.argument, way) : [])
      : head === "*" || (p.key.name ?? String(p.key.value)) === String(head) ? (bad(p.value, rest) ? go(p.value, rest) : []) : []);
    if (T === "ArrayExpression") return node.elements.flatMap((e, i) => !e ? [] : e.type === "SpreadElement" ? (bad(e.argument, ["*", ...rest]) ? go(e.argument, ["*", ...rest]) : []) : head === "*" || node.loose || i === head ? (bad(e, rest) ? go(e, rest) : []) : []);
    if (T === "CallExpression" && node.callee.type === "MemberExpression") {
      const m = node.callee.property.name, cb = node.arguments[0];
      if (m === "map" && isFn(cb)) return returnsOf(cb).flatMap(r => bad(r, rest) ? go(r, rest) : []);
      if (["filter", "slice", "sort", "reverse", "concat"].includes(m)) return [node.callee.object, ...(m === "concat" ? node.arguments : [])].flatMap(n => bad(n, way) ? go(n, way) : []);
    }
    return [{ node, way }];
  }
  const out = [];
  const report = (n, where, tail = "", into = "") => { const f = fileOf(n); out.push({ file: f.file, line: n.loc.start.line, value: src(n).slice(0, 160) + tail, where, into }); };
  const seen = new Set();
  const once = (node, where, w, into) => { const k = idOf(node) + words(w); if (!seen.has(k)) { seen.add(k); report(node, where, words(w), into); } };
  const sink = (n, where) => { steps = 0;
    for (const leaf of raw(n, null)) {
      steps = 0;
      let from = leaf, way = [];
      while (from.type === "MemberExpression" && !from.computed) { way.unshift(from.property.name); from = from.object; }
      const b = from.type === "Identifier" && from.scope ? from.scope.get(from.name) : null;
      const at = b && b.param && fileOf(leaf).file === "ui.js" ? blame(from, way) : [];
      for (const { node, way: w } of at.length && !at.some(a => a.node === from) ? at : [{ node: leaf, way: [] }]) {
        once(node, where, w, node === leaf ? "" : src(leaf));
      }
    } };
  const concat = n => n.type === "BinaryExpression" && n.operator === "+" ? [...concat(unparen(n.left)), ...concat(unparen(n.right))] : [n];
  let templates = 0;
  for (const n of all) {
    const call = n.parent?.type === "CallExpression" && n.parent.arguments[0] === n ? unparen(n.parent.callee) : null;
    if (call && ["$", "$$", "querySelector", "querySelectorAll", "closest", "matches"].includes(call.name || call.property?.name)) continue;   // a selector, not HTML
    if (isHtml(n)) { templates++; n.expressions.forEach(e => sink(e, "template")); }
    if (n.type === "BinaryExpression" && n.operator === "+" && !(n.parent.type === "BinaryExpression" && n.parent.operator === "+")) {
      const parts = concat(n);
      if (parts.some(p => isHtml(p) || p.type === "Literal" && typeof p.value === "string" && HTML.test(p.value))) parts.forEach(p => sink(p, "join"));
    }
    if (n.type === "AssignmentExpression" && n.left.type === "MemberExpression" && ["innerHTML", "outerHTML"].includes(n.left.property.name)) sink(n.right, "innerHTML");
    if (n.type === "CallExpression" && unparen(n.callee).property?.name === "insertAdjacentHTML") sink(n.arguments[1], "innerHTML");
    // The page's own ways to show HTML; a local function of the same name is not one.
    if (n.type === "CallExpression") { const c = unparen(n.callee), at = { modal: 1, childModal: 1, paint: 0, paintPart: 1 };
      const name = c.type === "Identifier" ? c.name : c.type === "MemberExpression" && !c.computed && rootName(c.object) ? c.property.name : "";
      if (Object.hasOwn(at, name) && n.arguments[at[name]] && (c.type !== "Identifier" || (c.scope.get(name) ?? globalScope.names.get(name)) === globalScope.names.get(name))) sink(n.arguments[at[name]], name); }
    // A parameter named ...Html takes HTML, so what each call gives it is looked at there.
    if (isFn(n)) for (const b of n.inner.names.values()) if (b.param && htmlName(b.name)) {
      steps = 0;
      const at = n.params[b.param.i], id = { type: "Identifier", name: b.name, scope: n.inner, start: at.start, end: at.end, loc: at.loc, parent: n };
      for (const { node, way } of blame(id, [])) if (node !== id) once(node, "html argument", way, b.name);
    }
    if (n.type === "Property" && !n.computed && htmlName(n.key.name) && n.parent.type === "ObjectExpression" && !isFn(n.value)) sink(n.value, "html option");
    if (n.type === "VariableDeclarator" && n.id.type === "Identifier" && htmlName(n.id.name) && n.init && !isFn(n.init)) sink(n.init, "html name");
    if (isFn(n)) { const nm = n.id?.name || (n.parent.type === "VariableDeclarator" ? n.parent.id.name : n.parent.type === "Property" ? n.parent.key.name : ""); if (htmlName(nm)) returnsOf(n).forEach(r => sink(r, "html return")); }
  }
  /* A value already written as HTML and escaped again shows its entities as text. */
  const TAG = /<\/?(a|b|br|button|code|div|i|li|option|p|small|span|svg|td|tr|ul)\b/;
  const markup = (n, env, deep = 0) => { n = unparen(n);
    if (!n || deep > 6 || ++steps > 4000) return false;
    const T = n.type, any = ns => ns.some(x => markup(x, env, deep + 1));
    if (T === "TemplateLiteral") return n.quasis.some(q => TAG.test(q.value.raw)) || any(n.expressions);
    if (T === "BinaryExpression") return n.operator === "+" && any([n.left, n.right]);
    if (T === "ConditionalExpression") return any([n.consequent, n.alternate]);
    if (T === "LogicalExpression") return any(n.operator === "&&" ? [n.right] : [n.left, n.right]);
    if (T === "ArrayExpression") return any(n.elements.filter(e => e && e.type !== "SpreadElement"));
    if (T === "Identifier" || T === "MemberExpression") { if (htmlName(T === "Identifier" ? n.name : n.property.name)) return true;
      const os = origins(n, env, []); return !!os && os.some(o => o.node !== n && guard("k" + idOf(o.node) + envKey(o.env), () => markup(o.node, o.env, deep + 1), false)); }
    if (T === "CallExpression") { const c = unparen(n.callee), name = c.name || c.property?.name;
      if (["esc", "jsq", "safeHref"].includes(name) || htmlName(name)) return true;
      if (c.type === "MemberExpression") { if (name === "join" || SAME_METHODS.has(name)) return markup(c.object, env, deep + 1); if (name === "replace") return false;
        if (isArrayMethod.has(name)) { const cbs = callbackValues(n, env); return !!cbs && cbs.some(({ fn, env: e }) => returnsOf(fn).some(r => markup(r, e, deep + 1))); } }
      const fns = fnsOf(c, env); return !!fns && fns.some(({ fn, env: e }) => { if (nested(fn, env)) return false; const f = frame(fn, n.arguments, env, e); return returnsOf(fn).some(r => markup(r, f, deep + 1)); }); }
    return false; };
  const twice = [];
  for (const n of all) if (n.type === "CallExpression" && n.arguments[0]) { const c = unparen(n.callee);
    if (c.type !== "Identifier" || !["esc", "text", "jsq", "e"].includes(c.name)) continue;
    steps = 0;
    if (!markup(n.arguments[0], null)) continue;
    // Through a component's parameter, the call that gave it markup is the place to look.
    steps = 0;
    const from = n.arguments[0].type === "Identifier" && origins(n.arguments[0], null, []) || [];
    const places = from.filter(o => { steps = 0; return !isHtml(o.node) && markup(o.node, o.env); }).map(o => o.node);
    if (from.length && !places.length) continue;     // a component's option that takes text or a whole block
    for (const at of places.length ? places : [n]) twice.push({ file: fileOf(at).file, line: at.loc.start.line, value: src(at).slice(0, 160) });
  }
  return { templates, found: out, twice };
}
module.exports = { analyse, parserProblem };
if (require.main === module) {
  const problem = parserProblem();
  if (problem) { process.stderr.write(problem); process.exit(3); }
  const input = JSON.parse(fs.readFileSync(0, "utf8"));
  process.stdout.write(JSON.stringify(analyse(input)));
}
