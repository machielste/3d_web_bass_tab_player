export const $ = id => document.getElementById(id);

export function node(tag, className, text = '') {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

export const fileName = path => path?.split(/[\\/]/).pop() || '';
