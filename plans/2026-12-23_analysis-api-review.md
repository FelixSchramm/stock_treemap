# Review of the analysis API (#229)

1. Check AC1–AC4 against the bundled demo snapshot and inspect the shared
   Streamlit callers and snapshot cache.
2. Verify that invalid control values and an empty signal card have German
   explanations. Run the focused regression tests before and after the fixes.
3. Run the full locked test suite and Ruff for AC5. Match the tested commit to
   the GitHub PR head before merging.
