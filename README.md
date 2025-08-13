# 🚀 AI Marketing Content Crawler

## 📄 Description

A minimal but functional prototype for automatically crawling real web pages and generating recommendations for improving conversion rates (CRO).
The project tests the key hypothesis: whether it is possible to extract a website’s content and visual elements, analyze them using AI, and provide practical improvements for marketing performance.

---

## 🖥️ Demo

Deployed version: **In development**

**Key features:**
- Input one or multiple page URLs
- Automatic crawling (including JavaScript rendering)
- Extraction of text, meta tags, and DOM structure
- Saving full-page screenshots
- AI analysis to generate CRO recommendations
- Final page score (0–100)
- Ability to share results via a link

---

## ⚙️ Technologies

- **Language**: Python
- **Framework**: Django, Django REST Framework
- **Crawling**: Playwright (with JavaScript rendering support)
- **Database**: PostgreSQL
- **Containerization**: Docker & docker-compose
- **Linter**: flake8
- **Formatter**: black
- **Testing**: Pytest

---

## 📝 Installation & Run

### 🔧 Prerequisites
- Python >= 3.12
- Docker and docker-compose
- Git

---

### 💻 Local setup

1. **Clone the repository**
```bash
git clone <https://gitlab.com/ai-marketing-content-crawler/marketing-backend.git>
cd <marketing-backend>
