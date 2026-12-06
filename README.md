# Tech blog (Jekyll + GitHub Pages)

## Publish
1. Create a repo named `YOUR-USERNAME.github.io` and push these files to `main`.
2. Repo Settings > Pages > Source: "Deploy from a branch" > `main` / root.
3. Edit `_config.yml` (title, url, social links).

## Write a post
Add `_posts/YYYY-MM-DD-title.md`:

    ---
    title: "My post"
    tags: [detection-engineering, sigma]
    ---
    Markdown here.

Commit and push. The site rebuilds in about a minute.

## Preview locally (optional)
    bundle install
    bundle exec jekyll serve   # http://localhost:4000

Put images in `assets/img/` and reference them as `![alt](/assets/img/file.png)`.
