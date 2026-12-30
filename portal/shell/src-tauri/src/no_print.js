// document.execCommand('print') opens the print dialog too, past the `print` that Bob replaced.
{
  const all = Document.prototype, run = all.execCommand;
  all.execCommand = function (name, ...more) { name = String(name); return /^print$/i.test(name) ? false : run.call(this, name, ...more); };
}
