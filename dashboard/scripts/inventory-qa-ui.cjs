// Read-only AST inventory of visible text and labels; never inspect secrets/API data.
const fs = require('fs');
const path = require('path');
const parser = require('@babel/parser');
const root = path.resolve(__dirname, '../..');
const out = path.join(root, 'docs/manuals/eoc-qa-20260921/介面詞彙');
const rows = [];
function files(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap(e =>
    e.isDirectory() ? (e.name === 'api' ? [] : files(path.join(dir, e.name))) :
      /\.js$/.test(e.name) ? [path.join(dir, e.name)] : []);
}
for (const file of ['pages', 'components', 'features/qa', 'lib'].flatMap(p => files(path.join(root, 'dashboard', p)))) {
  const ast = parser.parse(fs.readFileSync(file, 'utf8'), { sourceType: 'unambiguous', plugins: ['jsx'] });
  function walk(n, parent, hidden=false) {
    if (!n || typeof n !== 'object') return;
    if (n.type === 'JSXElement' && n.openingElement.name.name === 'style') return;
    let value = null;
    if (n.type === 'JSXText') value = n.value;
    if (n.type === 'StringLiteral' && parent && (
      parent.type === 'JSXAttribute' && ['title','label','placeholder','aria-label'].includes(parent.name.name) ||
      parent.type === 'ObjectProperty' && ['title','label'].includes(parent.key.name || parent.key.value))) value = n.value;
    if (value) {
      value = value.replace(/\s+/g, ' ').trim();
      if (value && /[\p{L}]/u.test(value) && value.length <= 80)
        rows.push({text:value, file:path.relative(root,file).replaceAll('\\','/'),line:n.loc.start.line});
    }
    for (const [k,v] of Object.entries(n)) if (!['loc','extra','comments'].includes(k)) {
      if (Array.isArray(v)) v.forEach(c => walk(c,n)); else if(v && typeof v === 'object') walk(v,n);
    }
  }
  walk(ast,null);
}
const normalize = s => s.toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
const units = JSON.parse(fs.readFileSync(path.join(out,'units.json'),'utf8'));
const unique = [...new Map(rows.map(r => [r.text, r])).values()];
for (const row of unique) {
  const text = normalize(row.text);
  row.relatedPages = units.filter(u=>u.aliases.some(a=> {
    const alias=normalize(a); return alias.length >= 3 && (text.includes(alias) || alias.includes(text));
  })).map(u=>u.page);
}
fs.writeFileSync(path.join(out,'ui-text-inventory.json'),JSON.stringify(unique,null,2));
console.log(JSON.stringify({strings:unique.length,linked:unique.filter(r=>r.relatedPages.length).length}));
console.log(unique.filter(r=>!r.relatedPages.length && r.text.length<30).map(r=>r.text).join('\n'));
