.text
.globl algorithm
.type algorithm, @function
algorithm:
    movq %rdi, %rax
    addq %rsi, %rax
    addq %rsi, %rax
    addq %rsi, %rax
    addq %rsi, %rax
    addq %rsi, %rax
    addq %rsi, %rax
    addq %rsi, %rax
    addq %rsi, %rax
    ret
.size algorithm, .-algorithm
.section .note.GNU-stack,"",@progbits
