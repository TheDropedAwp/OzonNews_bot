from enum import StrEnum


class AdminState(StrEnum):
    EDIT_POST = "edit_post"
    EDIT_PREVIEW = "edit_preview"
    SET_CUSTOM_TIME = "set_custom_time"
    REJECTION_REASON = "rejection_reason"
    ADD_SOURCE = "add_source"
    ADD_SLOT = "add_slot"
    EDIT_ANALYZE_PROMPT = "edit_analyze_prompt"
    EDIT_GENERATE_PROMPT = "edit_generate_prompt"
