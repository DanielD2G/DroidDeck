#ifndef DROIDDECK_SNAPDRAGON_FG_H
#define DROIDDECK_SNAPDRAGON_FG_H
#include <android/hardware_buffer.h>

#ifdef __cplusplus
extern "C" {
#endif
int snapdragon_supported(void);
void snapdragon_stop(void);
void snapdragon_reset(void);
/* Replaces the producer sync fd with a display fence. Close extra even on a history seed.
 * -1 fails, 0 seeds or skips a busy engine, 1 produces the midpoint to display before real. Both returned fds belong to the caller. */
int snapdragon_frame(AHardwareBuffer *real, AHardwareBuffer *next, int *ready, int *extra);
#ifdef __cplusplus
}
#endif
#endif
