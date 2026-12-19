# OBZEN Listen documentation

The product guides explain setup, captions, languages and recovery for a first-time Android user. [Product Markdown sources](product/)

The engineering handbook covers the Flutter app, speech processing, firmware, interfaces, data, tests and release checks. Its editable Markdown is in `internal/`. That directory is excluded from Git and must travel through an approved private channel when sharing the sources. Both libraries describe this folder’s implementation and use fictional examples.

## Build and open the libraries

From `obzen-listen/docs`, use Python 3.12 or later.

```powershell
python -m pip install -r requirements.txt
python publish.py build
python publish.py verify
```

The default output is `Downloads/OBZEN Listen Documentation` when the profile has a Downloads directory, or `docs/artifacts` otherwise. Each library has an `index.html`, four chapter PDFs and one combined PDF in its own `pdf` folder. Articles flow across pages in the PDFs. The contents link to headings and show page numbers. Open `Product/index.html` or `Internal/index.html` with a browser. Search matches words in article titles and body text. The chapter catalogs and each article’s navigation also work offline. Edit the Markdown first, then rebuild. The first heading names the chapter, second-level headings split articles, and third-level headings create article sections. Use `--output <directory>` to build and verify into a different location. Add `--public-only` to build and verify the public side independently.

## Engineering access

The Windows build configures access on the engineering source and export directories for the current Windows user, SYSTEM, and local administrators. The protected parent directory also gates its files when opened offline. On Unix the script restricts the engineering root directories to the owner. Keep the split when copying or publishing. Share only the `Product` subtree for public access. For team hosting, apply your organization’s identity controls to the entire `Internal` subtree, including CSS, JavaScript and PDFs.

For an authorization-protected local HTTP preview, run `python publish.py serve`. Use the local addresses printed in the terminal. The engineering catalog, articles and every download need the `engineering` login and the generated password printed by the server. Credentials stay in the terminal and are not published. The server listens only on localhost and is intended for local preview. `Ctrl+C` stops it. Offline files continue to use OS permissions.

## Verify changes

`publish.py verify` checks the article and chapter transitions, the catalog and local links, PDF outline structure and linked contents, expected headings in every export, rendered PDF page bounds, localhost authorization gates for every internal resource, and representative local access-control entries. Open the generated catalogs in a browser after making search or layout changes.
