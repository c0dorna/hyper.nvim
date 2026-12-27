/* A small covey, kept in a fixed array. */
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>

#define MAX_COVEY 8
#define LOG(msg) fprintf(stderr, "covey: %s\n", msg)

typedef enum { RESTING, LAYING, FLYING } state_t;

typedef struct {
  const char *name;
  state_t state;
  unsigned eggs;
  float weight;
} quail_t;

static bool can_lay(const quail_t *quail) {
  return quail->state != FLYING && quail->weight > 0.12f;
}

// Every quail that is able to lays one more egg.
static int lay_all(quail_t *covey, int count) {
  int laid = 0;
  for (int i = 0; i < count; i++) {
    quail_t *quail = &covey[i];
    if (!can_lay(quail)) continue;
    quail->eggs += 1;
    laid++;
  }
  return laid;
}

int main(void) {
  quail_t covey[MAX_COVEY] = {
    { .name = "Ona", .state = RESTING, .eggs = 3, .weight = 0.14f },
    { .name = "Cody", .state = FLYING, .eggs = 0, .weight = 0.11f },
  };
  printf("%d new eggs\n", lay_all(covey, 2));
  return EXIT_SUCCESS;
}
