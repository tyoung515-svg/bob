// TypeScript source loader for the existing dependency-free DOM harnesses.
const fs=require('node:fs'),ts=require('typescript');
for(const ext of ['.tsx','.ts']) require.extensions[ext]=(mod,file)=>mod._compile(ts.transpileModule(fs.readFileSync(file,'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2021,esModuleInterop:true}}).outputText,file);
require.extensions['.css']=()=>{};
// These checks decide one card right after another. The pause between two decisions has its own check in p5-fixes.mjs, group 5.
const tsx=require.extensions['.tsx'];
require.extensions['.tsx']=(mod,file)=>{tsx(mod,file);if(mod.exports.pressGuard)Object.defineProperty(mod.exports.pressGuard,'until',{get:()=>0,set(){}})};
