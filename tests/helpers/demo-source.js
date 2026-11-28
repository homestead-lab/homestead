// The demo transport, web/js/demo.js and its demo-*.js parts (#1335), as
// index.html loads them. The default export is their text joined, for the tests
// that read the demo's answers or cut one out at its markers; files() is the
// order of the tags and run() runs each file in that order in a vm context, as
// the browser does. A part index.html does not load is missing here too.
// isDemoFile() is for the guards that read the page's own code: the demo's
// sample data is not UI copy.
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const WEB = path.join(__dirname, "..", "..", "web");

const isDemoFile = name => /^demo(-[a-z-]+)?\.js$/.test(path.basename(name));
const files = () => [...fs.readFileSync(path.join(WEB, "index.html"), "utf8")
  .matchAll(/<script src="\/js\/(demo(?:-[a-z-]+)?\.js)\?v=/g)].map(m => m[1]);
const text = file => fs.readFileSync(path.join(WEB, "js", file), "utf8");
const run = ctx => { for (const file of files()) vm.runInContext(text(file), ctx, { filename: file }); return ctx; };

module.exports = () => files().map(text).join("\n");
module.exports.files = files;
module.exports.text = text;
module.exports.run = run;
module.exports.isDemoFile = isDemoFile;
