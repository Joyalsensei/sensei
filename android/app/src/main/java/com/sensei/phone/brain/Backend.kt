package com.sensei.phone.brain

/**
 * Which brain is answering this session.
 *
 * Phase 2 only ever has the phone brain; the enum and the mode chip exist now
 * so Phase 5's relay can be added without reworking the UI or tool filtering.
 */
enum class Backend(val label: String) {
    PC("PC"),
    PHONE("PHONE"),
}
