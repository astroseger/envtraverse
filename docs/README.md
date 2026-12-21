# EnvTraverse project site

To publish the site, select the `main` branch and `/docs` folder in the
repository’s GitHub Pages settings. The homepage is [index.html](index.html).

## Local preview

Run this command from the repository root.

```sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory docs
```

Open [the local site](http://127.0.0.1:8000/) in your browser.
