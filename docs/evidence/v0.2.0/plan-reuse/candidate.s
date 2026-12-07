.text
.globl algorithm
.type algorithm, @function
algorithm:
    movq %rdi, %rax
    xorq %rsi, %rax
    ret
.size algorithm, .-algorithm
.section .note.GNU-stack,"",@progbits
