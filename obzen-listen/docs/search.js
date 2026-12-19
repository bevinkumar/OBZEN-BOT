const searchField = document.querySelector('#search');
const searchStatus = document.querySelector('#search-status');
const articles = [...document.querySelectorAll('[data-search-text]')];
const chapters = [...document.querySelectorAll('.catalog .card')];

function filterCatalog() {
  const terms = searchField.value.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  let matches = 0;
  for (const article of articles) {
    article.hidden = !terms.every(term => article.dataset.searchText.includes(term));
    if (!article.hidden) matches += 1;
  }
  for (const chapter of chapters) {
    chapter.hidden = !chapter.querySelector('[data-search-text]:not([hidden])');
  }
  searchStatus.textContent = terms.length ? `${matches} ${matches === 1 ? 'article' : 'articles'} found` : '';
}

searchField.addEventListener('input', filterCatalog);
