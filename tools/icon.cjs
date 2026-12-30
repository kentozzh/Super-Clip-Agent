const sharp = require('sharp')
const fs = require('node:fs')
const mark = fs
  .readFileSync('ui/mark.svg', 'utf8')
  .replace('<svg ', '<svg x="126" y="126" width="772" height="772" ')
const svg =
  '<svg width="1024" height="1024" xmlns="http://www.w3.org/2000/svg"><rect x="36" y="36" width="952" height="952" rx="222" fill="#17151d"/>' +
  mark +
  '</svg>'
sharp(Buffer.from(svg)).png().toFile('ui/icon.png')
