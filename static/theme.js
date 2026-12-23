/* Dastur ranglari — bitta joyda (index.html va login.html). Fon mayin yashil-kulrang, asosiy rang to'q yashil, urg'u tilla.
   Holat ranglari (qizil/sariq/yashil) ma'no beradi, ularni bezak uchun ishlatmang. */
tailwind.config = {
  darkMode: 'class',
  theme: { extend: {
    fontFamily: { sans: ['Inter', 'system-ui', 'sans-serif'] },
    colors: {
      white: '#fafcf9',   // kartochka: oppoq emas, yumshoq
      page: '#e6ece7',    // sahifa foni
      gold: '#e2b866',
      brand: { 50:'#e6f2ee', 100:'#cde5dd', 500:'#12806d', 600:'#0f6b5c', 700:'#0c574b', 900:'#0a3a32' },
      slate: { 50:'#f1f5f1', 100:'#e6ece7', 200:'#d5ded7', 300:'#bccac0', 400:'#86978d', 500:'#5a6c62', 600:'#45554c',
               700:'#2f3a36', 800:'#1f2825', 900:'#161d1a', 950:'#0e1412' },
      sky: { 50:'#edf4f6', 100:'#dbe9ee', 200:'#bdd6df', 300:'#93bdcb', 400:'#64a0b3', 500:'#3f8499', 600:'#2f6c80', 700:'#285869', 800:'#234856', 900:'#1d3a45', 950:'#12262e' },
      violet: { 50:'#f3f0f5', 100:'#e7e0ec', 200:'#d4c8dd', 300:'#b9a7c7', 400:'#9c84b0', 500:'#80659a', 600:'#6a5183', 700:'#57426c', 800:'#453456', 900:'#332640', 950:'#211929' },
      lime: { 400:'#e2b866' }
    },
    boxShadow: { card: '0 1px 2px rgba(22,40,32,.05), 0 10px 30px -14px rgba(22,40,32,.16)' }
  } }
};
