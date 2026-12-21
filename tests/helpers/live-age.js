"use strict";
/* Gives a test context the live-age helper as views-overview.js has it:
   liveAge, AGE_KINDS, paintLiveAges. A tree without it leaves them
   undefined, so a test says so by an assertion. */
const fs = require("node:fs"), vm = require("node:vm");
const between = require("./between");
const source = fs.readFileSync("web/js/views-overview.js", "utf8");
module.exports = context => {
  let code;
  try { code = between(source, "const AGE_KINDS", "// end of live ages"); } catch { return; }
  vm.runInContext(`${code}\nthis.AGE_KINDS = AGE_KINDS; this.liveAge = liveAge; this.paintLiveAges = paintLiveAges;`, context);
};
