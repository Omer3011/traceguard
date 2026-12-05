# Deploying the demo (free tier)

The default Docker image serves the scoring API and the analyst dashboard on `$PORT` (7860). It uses the trained model in `models/` and the six bundled sessions in `samples/`. It needs no database, no GPU and no secrets.

## Hugging Face Spaces (Docker SDK)

1. Create a new Space with SDK **Docker** and the blank template.
2. Push this repository to the Space. Its README must start with this front matter (keep it out of the GitHub README):

   ```yaml
   ---
   title: TraceGuard
   emoji: 🛡️
   colorFrom: gray
   colorTo: red
   sdk: docker
   app_port: 7860
   ---
   ```

3. The Space builds the `Dockerfile` and serves the dashboard at `https://<user>-traceguard.hf.space`.

## Render (free web service)

New → Web Service → connect the repository → Runtime **Docker**. Render sets `PORT` itself, and the image honours it. Free instances sleep when idle, so the first request takes about 30 seconds.

## Local

```bash
docker build -t traceguard .
docker run -p 7860:7860 traceguard            # dashboard on http://localhost:7860
docker compose up --build                     # full stack: bank :8000 + live scorer :8001
```
