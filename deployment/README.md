# Private Streamlit Community Cloud deployment

Deploy from the existing private repository **Mars3922/VC-DealScout**, on **codex/community-cloud-deploy**. Use **deployment/streamlit_app.py** as the entry point and select **Python 3.12** under Advanced settings. Community Cloud provides the start command, port, and HTTPS. Do not purchase a paid plan or make the repository or app public.

The deployment entry point checks that RapidOCR, headless OpenCV, ONNX Runtime, and the bundled model files are available. The entry-point requirements include both the main and OCR dependency sets. The hosted workflow uses the existing V6 scorer, OCR, prompts, rubric, and model. The local final V6 entry point and both freeze tags remain available.

## Account and secrets

1. Sign in at [Streamlit Community Cloud](https://share.streamlit.io/) and grant it access to the private GitHub repository. Community Cloud allows one private app per account.
2. Choose **Create app** from the GitHub repository, set the branch and entry point above, and choose Python 3.12. Keep the app private. Before uploading a deck, verify privacy in the app settings.
3. Paste the following settings in **Advanced settings → Secrets**, replacing the placeholder in the dashboard only. Prefer a dedicated, capped, expiring deployment key. Do not paste credentials into chat, source code, or deployment logs.

    ```toml
    OPENROUTER_API_KEY = "<enter the deployment key in Streamlit only>"
    OPENROUTER_MODEL = "deepseek/deepseek-v4.1-flash"
    ```

4. Deploy and check the app logs for successful Python and OCR dependency loading. Authorize viewer emails only after the synthetic smoke test.

## Files and concurrency

The hosted entry point admits one extraction or scoring job at a time in the app process. Each job uses its own temporary directory and a runtime credential file readable only by the process account on Linux. Uploaded PDFs, raw responses, usage logs, and local score files are removed when each job completes or raises an error. Extracted evidence and the downloadable result are retained in the viewer's Streamlit session. Download wanted results before leaving the session or rebooting. The app has no database or persistent disk. Uploads are capped at 15 MB and 32 slides; the existing encoded-request size guard still applies.

The original runs, held-out decks, assessments, and local demo files stay out of the deployment. Use public or synthetic test input. During a full smoke test, verify OCR actually runs on a cited numerical claim, the preliminary memo and download work, and the downloaded JSON replays without inference. Check peak memory during extraction and OCR and after a second run. Check that an uninvited account cannot access the app. If the free host cannot run the complete workflow, stop before inviting viewers and report the observed failure.

Drafted with assistance from Codex (OpenAI), based on Sijie Ma's direction.
