#ifndef TAG_IMAGE_H
#define TAG_IMAGE_H

#include <stdint.h>

// Embedded combined bootloader + tag application (vusion-full, see
// tools/gen_bootloader_image.py). g_tag_image_addr is the flash base address;
// index 0 of the array is the byte at that address.
extern const uint8_t g_tag_image[];
extern const uint32_t g_tag_image_len;
extern const uint16_t g_tag_image_addr;

#endif
