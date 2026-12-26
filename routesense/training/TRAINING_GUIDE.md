# Training the RouteSense topology model on free Colab

The model learns one job: **survey summary JSON → network topology JSON**. Its training
labels come from the rule-based designer, and only designs that passed all 9
verification checks were kept. A trained model should be just as safe and much
more flexible. Base model: Qwen2.5-1.5B-Instruct, QLoRA 4-bit, using Unsloth.

| Item | Value |
|---|---|
| Training sites | 2,244 (plus 96 validation and 60 test) |
| Tokens per site | about 2,200 |
| Optimizer steps | about 280 for one epoch (effective batch 8) |
| T4 time | about 45 to 65 min of training, plus about 10 min setup per session and 15 min GGUF export |
| Checkpoint | every 20 steps, about every 3 min |

So two or three free sessions are plenty, even if one of them dies.

---

## 0. On your laptop (already done, redo only if you change the code)

```powershell
cd routesense
venv\Scripts\python.exe training\generate_dataset.py --n 2400   # writes training\data\
venv\Scripts\python.exe training\make_bundle.py                 # writes training\routesense_training_bundle.zip
```

The bundle (1.5 MB) holds the data and the verifier the notebook uses to score the model.

## 1. One-time setup of the shared folder (your account)

1. Open drive.google.com and create a folder named **`RouteSense_Training`** in *My Drive*.
2. Upload `routesense/training/routesense_training_bundle.zip` into that folder.
3. Right-click the folder → **Share** → add your friend's Gmail → role **Editor**.
4. **Your friend** opens *Shared with me*, right-clicks `RouteSense_Training` →
   **Organize → Add shortcut → My Drive**. This step matters: the shortcut makes the folder
   appear at the *same path* (`/content/drive/MyDrive/RouteSense_Training`) in their Colab.
5. Upload `routesense/training/RouteSense_Topology_Training.ipynb` to colab.research.google.com
   (*File → Upload notebook*). Then *File → Save a copy in Drive*, move the copy into
   `RouteSense_Training`, and both accounts open the same notebook.

> Checkpoints are written by whoever is training. They are stored in the folder owner's
> Drive and use about 60 MB each, with only the last 3 kept. Check that your Drive has
> about 2 GB free for checkpoints and the final GGUF.

## 2. Start training (session 1)

1. Open the notebook → **Runtime → Change runtime type → T4 GPU → Save**.
2. **Runtime → Run all.**
3. Allow Drive access when asked (use the account that has the folder or shortcut).
4. Cell 4 should print `>>> Resuming from scratch`. Cell 6 prints the step count and time estimate.
5. Watch cell 8. Every 5 steps you get a `loss` line, and every 20 steps you get
   `[checkpoint saved at step N/…] safe to switch accounts now`.

What a healthy loss looks like: it starts around 1.0 to 1.5, falls below 0.3 within about 60 steps,
and ends around 0.05 to 0.15. The output is very structured, so a low loss is normal.
If it stays above 1.0 after 50 steps, stop and tell me.

Keep the tab open and visible. Free Colab can disconnect idle tabs after about 90 minutes.

## 3. When the session dies or the GPU quota runs out

You lose at most the steps since the last checkpoint (under 3 minutes of work).

1. Your friend opens **the same notebook** in their account (step 1.5).
2. **Runtime → Change runtime type → T4 GPU**, then **Runtime → Run all.**
3. Cell 4 now prints `>>> Resuming from /content/drive/MyDrive/RouteSense_Training/checkpoints/checkpoint-120`
   (or whichever step was last). Cell 8 continues from that step with the same optimizer and learning-rate
   schedule, so the final result is the same as one uninterrupted run.
4. If the session died *while* a checkpoint was being written, that folder is incomplete.
   The notebook prints `Skipping incomplete …` and uses the previous one automatically.

Do **not** change any setting in cell 1 between accounts, especially `BATCH`, `GRAD_ACC`,
`EPOCHS` or `MAX_STEPS`. The resume depends on them matching.

If you are running out of total time, set `MAX_STEPS = 150` **before the first run**. That is
about half the data, and it is usually still good for this task.

### Plan B: Hugging Face instead of Drive

Use this if Drive sharing is a problem. Create a free account at huggingface.co and make a **write**
token (*Settings → Access Tokens*). In cell 1 set `STORAGE = "hf"` and
`HF_REPO = "<your-username>/routesense-topology-ckpt"`. Both accounts paste the same token when
cell 4 asks. The repo is private, and the newest checkpoint is pushed after every save.

## 4. After training finishes

These cells run in the same session. If it died after cell 8 finished, run cells 1 to 4 and then cell 10 onwards.

- **Cell 9** saves the adapter to `RouteSense_Training/final_lora`.
- **Cell 10** generates topologies for 10 unseen test sites and runs our verifier on them.
  Target: valid JSON 10/10 and all checks passed on at least 8/10. Each site takes about 30 to 60 s.
  Note the printed numbers; they are good material for your report.
- **Cell 11** exports `routesense-topology.Q4_K_M.gguf` (about 1 GB) into the Drive folder.

## 5. Run it in the web app (on your laptop)

1. Install Ollama from ollama.com (Windows installer).
2. Download `routesense-topology.Q4_K_M.gguf` from Drive into `routesense/training/`
   (next to `Modelfile`).
3. Run:
   ```powershell
   cd routesense\training
   ollama create routesense-topology -f Modelfile
   ollama run routesense-topology "hi"    # quick check that it loads; Ctrl+D to exit
   ```
4. Switch the app to the model in `routesense/config.yaml`:
   ```yaml
   topology:
     designer: ollama
   ```
5. Restart the server. **Data & settings** should now list *Fine-tuned model via Ollama*.
   Open **Topology** and press **Design network**.
   If the model's design ever fails verification, the app feeds the errors back to it
   (up to `max_retries`) and then falls back to the rule designer. The app never shows an unverified design.

For the Gemini report, set the key before starting the server:
```powershell
$env:GEMINI_API_KEY = "your key from aistudio.google.com"
```

## Troubleshooting

| Problem | Fix |
|---|---|
| `CUDA out of memory` | Cell 1: `BATCH = 1`, `GRAD_ACC = 8` (same effective batch). Only change it before the first run, or restart from scratch. |
| No T4 available | That account's quota is used up. Switch accounts (section 3). |
| Cell 3 install errors | Runtime → Restart session, then Run all again. |
| `Skipping incomplete` on every checkpoint | Look inside `checkpoints/` on Drive. Delete broken folders and keep the newest folder that has `optimizer.pt`. |
| Friend's Colab cannot see the folder | They forgot *Add shortcut → My Drive* (step 1.4). |
| GGUF export fails | Run cell 9 first. The adapter on Drive is safe, so you can retry cell 11 in a fresh session after cells 1 to 4 and cell 10's loading part. |
| Ollama output is cut off or not JSON | Make sure you used our `Modelfile` (num_ctx 4096 and the ChatML template). |
