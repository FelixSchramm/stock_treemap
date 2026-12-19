"""Session state for Streamlit widgets hidden by navigation."""

from collections.abc import Sequence

import streamlit as st


def keep_state(keys: Sequence[str]) -> None:
    """Retain widget values of the area that is not rendered in this run."""
    for key in keys:
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]
