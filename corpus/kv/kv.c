/* Tiny key-value store driven by stdin commands. Written the way legacy C often is:
 * fixed-size key buffer, strcpy, manual malloc/free, hand-rolled linked list.
 * Latent bug: set() copies the key with strcpy() into a 16-byte field. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct node {
    char key[16];
    char *val;
    struct node *next;
};

static struct node *head;

static struct node *find(const char *k)
{
    for (struct node *n = head; n; n = n->next)
        if (strcmp(n->key, k) == 0)
            return n;
    return NULL;
}

static void set(const char *k, const char *v)
{
    struct node *n = find(k);
    if (!n) {
        n = malloc(sizeof *n);
        n->val = NULL;
        n->next = head;
        strcpy(n->key, k); /* no bounds check */
        head = n;
    }
    free(n->val);
    n->val = malloc(strlen(v) + 1);
    strcpy(n->val, v);
}

static void del(const char *k)
{
    struct node **pp = &head;
    while (*pp) {
        if (strcmp((*pp)->key, k) == 0) {
            struct node *d = *pp;
            *pp = d->next;
            free(d->val);
            free(d);
            return;
        }
        pp = &(*pp)->next;
    }
}

int main(void)
{
    char line[256], cmd[8], k[128], v[128];
    while (fgets(line, sizeof line, stdin)) {
        int n = sscanf(line, "%7s %127s %127s", cmd, k, v);
        if (n >= 3 && strcmp(cmd, "SET") == 0) {
            set(k, v);
            printf("OK\n");
        } else if (n >= 2 && strcmp(cmd, "GET") == 0) {
            struct node *x = find(k);
            printf("%s\n", x ? x->val : "(nil)");
        } else if (n >= 2 && strcmp(cmd, "DEL") == 0) {
            del(k);
            printf("OK\n");
        } else if (n >= 1 && strcmp(cmd, "DUMP") == 0) {
            for (struct node *x = head; x; x = x->next)
                printf("%s=%s\n", x->key, x->val);
        } else {
            printf("ERR\n");
        }
    }
    return 0;
}
