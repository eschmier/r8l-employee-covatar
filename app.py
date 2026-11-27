"""Entry point. Streamlit auto-discovers pages/ for the sidebar nav."""
import streamlit as st

st.set_page_config(page_title="Employee Avatar Studio", page_icon="🧑‍🎨", layout="centered")

st.title("Employee Avatar Studio")
st.write(
    "Create a custom employee avatar from your headshot, refine it, and "
    "submit it to HR for approval."
)

col1, col2 = st.columns(2)
with col1:
    st.page_link("pages/1_Employee.py", label="I'm an employee - create my avatar", icon="🙋")
with col2:
    st.page_link("pages/2_HR_Admin.py", label="I'm on HR - review submissions", icon="🗂️")

st.divider()
st.caption(
    "All avatars are generated and reviewed through Rotational Endeavor, "
    "including an automated safety/IP check before any avatar can be "
    "submitted for HR approval."
)
