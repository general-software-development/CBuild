#include <iostream>

extern "C" {
    int c1(void);
    int c2(void);
    int c3(void);
}

int cpp1();
int cpp2();
int cpp3();
int cpp4();

int main() {
    std::cout << "Hello from CBuild!\n";
    std::cout << "C result: " << c1() + c2() + c3() << "\n";
    std::cout << "C++ result: " << cpp1() + cpp2() + cpp3() + cpp4() << "\n";
    return 0;
}
