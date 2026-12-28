declare module 'css-tree/tokenizer' {
  export const tokenTypes: Record<string,number>;
  export function tokenize(source:string, visit:(type:number,start:number,end:number)=>void):void;
}
declare module 'css-tree/utils' {
  export const ident: {decode:(text:string)=>string};
}
