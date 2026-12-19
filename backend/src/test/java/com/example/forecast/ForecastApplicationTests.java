package com.example.forecast;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.util.UUID;

@SpringBootTest(properties = "spring.flyway.enabled=false")
class ForecastApplicationTests {

	/** Задаёт одноразовый пароль для проверки запуска тестового контекста. */
	@DynamicPropertySource
	static void testAdmin(DynamicPropertyRegistry registry) {
		String password = UUID.randomUUID().toString();
		registry.add("forecast.admin.password", () -> password);
	}

	@Test
	void contextLoads() {
	}

}
